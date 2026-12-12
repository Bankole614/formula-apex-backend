import json
import time
import uuid
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Security
from fastapi.security import HTTPAuthorizationCredentials
import aiosqlite

from ..database import get_db
from ..schemas.leaderboard import LeaderboardSubmission, LeaderboardEntryResponse
from ..services.anti_cheat import validate_lap_time, validate_ghost_telemetry
from ..core.rate_limit import rate_limit_submissions
from ..core.security import bearer_scheme, verify_player_token

router = APIRouter(prefix="/api/leaderboard", tags=["Leaderboards"])


@router.get("", response_model=List[LeaderboardEntryResponse])
async def get_leaderboard(
    track: str = Query(..., description="Track name (e.g. 'Default', 'Silverstone')"),
    limit: int = Query(50, ge=1, le=100),
    db: aiosqlite.Connection = Depends(get_db),
):
    """
    Fetch top lap records for a specific circuit, sorted by fastest lap time.
    """
    cursor = await db.execute(
        """
        SELECT l.id, l.track_name, l.driver_name, l.team_name, l.car_color, l.time_ticks,
               l.time_formatted, l.sectors_json, l.compound, l.has_ghost, l.created_at,
               l.user_id, l.username AS rec_username, l.nationality AS rec_nat,
               l.helmet_json, l.driver_ovr,
               u.username AS live_username, u.display_name AS live_display_name, u.nationality AS live_nat
        FROM leaderboards l
        LEFT JOIN users u ON l.user_id = u.user_id
        WHERE LOWER(l.track_name) = LOWER(?)
        ORDER BY l.time_ticks ASC
        LIMIT ?;
        """,
        (track.strip(), limit),
    )
    rows = await cursor.fetchall()

    results = []
    for r in rows:
        sectors = None
        if r["sectors_json"]:
            try:
                sectors = json.loads(r["sectors_json"])
            except Exception:
                sectors = None

        helmet = None
        if r["helmet_json"]:
            try:
                helmet = json.loads(r["helmet_json"])
            except Exception:
                helmet = None

        verified_username = r["live_username"] or r["rec_username"] or None
        is_verified = bool(verified_username)
        nat = (r["live_nat"] or r["rec_nat"] or "").strip().upper()
        display_name = r["live_display_name"] if r["live_display_name"] else r["driver_name"]

        results.append(
            LeaderboardEntryResponse(
                id=r["id"],
                trackName=r["track_name"],
                driverName=display_name,
                teamName=r["team_name"] or "Apex GP",
                carColor=r["car_color"] or "#e10600",
                timeTicks=r["time_ticks"],
                timeFormatted=r["time_formatted"],
                sectors=sectors,
                compound=r["compound"] or "M",
                date=str(r["created_at"])[:10],
                hasGhost=bool(r["has_ghost"]),
                verified=is_verified,
                username=verified_username,
                nationality=nat,
                helmet=helmet,
                driverOvr=int(r["driver_ovr"]) if r["driver_ovr"] is not None else None,
            )
        )
    return results


@router.post("", dependencies=[Depends(rate_limit_submissions)])
async def submit_lap_record(
    sub: LeaderboardSubmission,
    auth: Optional[HTTPAuthorizationCredentials] = Security(bearer_scheme),
    db: aiosqlite.Connection = Depends(get_db),
):
    """
    Submit a completed race / qualifying lap time. Validates against anti-cheat physics & ghost thresholds.
    """
    # 1. Physical lap time validation
    if not validate_lap_time(sub.trackName, sub.timeTicks, sub.sectors):
        raise HTTPException(
            status_code=400,
            detail="Lap time failed physics validation check.",
        )

    # 2. Ghost telemetry integrity validation
    if sub.ghostData and not validate_ghost_telemetry(sub.ghostData, sub.timeTicks):
        raise HTTPException(
            status_code=400,
            detail="Ghost telemetry failed anti-cheat verification (speed threshold or teleportation detected).",
        )

    # 3. Check compound code
    compound_code = "M"
    if isinstance(sub.compound, int):
        compound_map = {0: "S", 1: "M", 2: "H", 3: "W"}
        compound_code = compound_map.get(sub.compound, "M")
    elif isinstance(sub.compound, str):
        compound_code = sub.compound.upper()[:1]

    # 4. Resolve optional verified user account from Bearer JWT
    verified_user_id = None
    verified_username = None
    driver_name = sub.driverName.strip()
    nat = (sub.nationality or "").strip().upper()[:4]
    if auth and auth.credentials:
        payload = verify_player_token(auth.credentials.strip())
        if payload and payload.get("sub"):
            u_row = await (
                await db.execute(
                    "SELECT user_id, username, display_name, nationality FROM users WHERE user_id = ?;",
                    (str(payload["sub"]),),
                )
            ).fetchone()
            if u_row:
                verified_user_id = u_row["user_id"]
                verified_username = u_row["username"]
                driver_name = u_row["display_name"] or driver_name
                if u_row["nationality"]:
                    nat = u_row["nationality"]

    # 5. Insert record
    record_id = f"rec_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
    sectors_str = json.dumps(sub.sectors) if sub.sectors else None
    ghost_str = json.dumps(sub.ghostData) if sub.ghostData else None
    helmet_str = json.dumps(sub.helmet) if isinstance(sub.helmet, dict) else None
    has_ghost = 1 if sub.ghostData else 0

    await db.execute(
        """
        INSERT INTO leaderboards (
            id, track_name, driver_name, team_name, car_color,
            time_ticks, time_formatted, sectors_json, compound,
            has_ghost, ghost_data_json, user_id, username, nationality, helmet_json, driver_ovr
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
        """,
        (
            record_id,
            sub.trackName.strip(),
            driver_name,
            sub.teamName or "Apex GP",
            sub.carColor or "#e10600",
            sub.timeTicks,
            sub.timeFormatted,
            sectors_str,
            compound_code,
            has_ghost,
            ghost_str,
            verified_user_id,
            verified_username,
            nat,
            helmet_str,
            sub.driverOvr,
        ),
    )
    await db.commit()

    return {
        "success": True,
        "recordId": record_id,
        "verified": bool(verified_username),
        "message": "Lap time recorded successfully.",
    }


@router.get("/ghost/{record_id}")
async def get_ghost_telemetry(
    record_id: str,
    db: aiosqlite.Connection = Depends(get_db),
):
    """
    Fetch full tick-by-tick ghost telemetry for ghost replay vs. other players worldwide.
    """
    cursor = await db.execute(
        "SELECT ghost_data_json, track_name, driver_name, time_formatted FROM leaderboards WHERE id = ?;",
        (record_id,),
    )
    row = await cursor.fetchone()
    if not row or not row["ghost_data_json"]:
        raise HTTPException(status_code=404, detail="Ghost telemetry not found for this record.")

    return {
        "recordId": record_id,
        "track": row["track_name"],
        "driver": row["driver_name"],
        "time": row["time_formatted"],
        "telemetry": json.loads(row["ghost_data_json"]),
    }
