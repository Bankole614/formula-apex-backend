import json
import re
import secrets
from typing import Any, Dict, Optional
import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, status

from ..database import get_db
from ..core.rate_limit import SlidingWindowRateLimiter
from ..core.security import (
    create_player_token,
    get_current_player_payload,
    hash_password,
    verify_password,
)
from ..schemas.auth import (
    AuthResponse,
    ChangePasswordRequest,
    LoginRequest,
    ProfileUpdateRequest,
    PublicProfileResponse,
    RegisterRequest,
    UserProfileOut,
)

router = APIRouter(tags=["User Accounts & Profiles"])

rate_limit_auth = SlidingWindowRateLimiter(times=15, seconds=60)
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,24}$")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _row_to_user(row: aiosqlite.Row) -> UserProfileOut:
    return UserProfileOut(
        userId=row["user_id"],
        username=row["username"],
        displayName=row["display_name"],
        driverNumber=int(row["driver_number"] or 1),
        nationality=row["nationality"] or "",
        bio=row["bio"] or "",
        accentColor=row["accent_color"] or "#ff2d20",
        createdAt=str(row["created_at"]) if row["created_at"] else None,
    )


async def _fetch_career_dict(db: aiosqlite.Connection, user_id: str) -> Optional[Dict[str, Any]]:
    cursor = await db.execute(
        """
        SELECT user_id, driver_name, team_id, level, xp, rd_points,
               upgrades_json, stats_json, updated_at
        FROM career_profiles
        WHERE user_id = ?;
        """,
        (user_id,),
    )
    row = await cursor.fetchone()
    if not row:
        return None
    return {
        "userId": row["user_id"],
        "driverName": row["driver_name"],
        "teamId": row["team_id"] or "scuderia",
        "level": row["level"] or 1,
        "xp": row["xp"] or 0,
        "rdPoints": row["rd_points"] or 0,
        "upgrades": json.loads(row["upgrades_json"]) if row["upgrades_json"] else {},
        "stats": json.loads(row["stats_json"]) if row["stats_json"] else {},
        "updatedAt": str(row["updated_at"]),
    }


@router.post("/api/auth/register", response_model=AuthResponse, dependencies=[Depends(rate_limit_auth)])
async def register_account(req: RegisterRequest, db: aiosqlite.Connection = Depends(get_db)):
    """Create a cross-device driver profile, optionally claiming an existing guest userId."""
    username = req.username.strip().lower()
    if not USERNAME_RE.match(username):
        raise HTTPException(
            status_code=400,
            detail="Username must be 3–24 characters using letters, numbers, _, . or -.",
        )

    existing = await (
        await db.execute("SELECT user_id FROM users WHERE LOWER(username) = ?;", (username,))
    ).fetchone()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="That driver handle is already taken. Try another one.",
        )

    # Reuse the guest user_id if provided and not already claimed by another registered user
    user_id = f"driver_{secrets.token_hex(6)}"
    candidate_guest = (req.guestUserId or "").strip()
    if candidate_guest and len(candidate_guest) >= 6 and len(candidate_guest) <= 64 and candidate_guest != "driver_local":
        claimed = await (
            await db.execute("SELECT user_id FROM users WHERE user_id = ?;", (candidate_guest,))
        ).fetchone()
        if not claimed:
            user_id = candidate_guest

    display_name = (req.displayName or "").strip() or username
    driver_number = int(req.driverNumber or 1)
    nationality = (req.nationality or "").strip().upper()[:4]
    pw_hash = hash_password(req.password)

    await db.execute(
        """
        INSERT INTO users (
            user_id, username, display_name, driver_number, nationality, bio, accent_color, password_hash
        )
        VALUES (?, ?, ?, ?, ?, '', '#ff2d20', ?);
        """,
        (user_id, username, display_name, driver_number, nationality, pw_hash),
    )
    await db.commit()

    user_row = await (await db.execute("SELECT * FROM users WHERE user_id = ?;", (user_id,))).fetchone()
    user = _row_to_user(user_row)
    career = await _fetch_career_dict(db, user_id)
    token = create_player_token(user_id, user.displayName, expires_in_seconds=86400 * 60)

    return AuthResponse(token=token, user=user, career=career)


@router.post("/api/auth/login", response_model=AuthResponse, dependencies=[Depends(rate_limit_auth)])
async def login_account(req: LoginRequest, db: aiosqlite.Connection = Depends(get_db)):
    """Authenticate an existing driver profile and return a signed JWT plus cloud career save."""
    username = req.username.strip().lower().lstrip("@")
    row = await (
        await db.execute("SELECT * FROM users WHERE LOWER(username) = ?;", (username,))
    ).fetchone()
    if not row or not verify_password(req.password, row["password_hash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
        )

    await db.execute(
        "UPDATE users SET last_login_at = CURRENT_TIMESTAMP WHERE user_id = ?;",
        (row["user_id"],),
    )
    await db.commit()

    user = _row_to_user(row)
    career = await _fetch_career_dict(db, user.userId)
    token = create_player_token(user.userId, user.displayName, expires_in_seconds=86400 * 60)

    return AuthResponse(token=token, user=user, career=career)


@router.get("/api/auth/me")
async def get_my_profile(
    payload: dict = Depends(get_current_player_payload),
    db: aiosqlite.Connection = Depends(get_db),
):
    """Return the authenticated user's profile and latest cloud career save."""
    user_id = str(payload["sub"])
    row = await (await db.execute("SELECT * FROM users WHERE user_id = ?;", (user_id,))).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Account not found.")
    user = _row_to_user(row)
    career = await _fetch_career_dict(db, user_id)
    return {"user": user, "career": career}


@router.patch("/api/auth/profile", response_model=UserProfileOut)
async def update_my_profile(
    req: ProfileUpdateRequest,
    payload: dict = Depends(get_current_player_payload),
    db: aiosqlite.Connection = Depends(get_db),
):
    """Update editable driver identity fields for the signed-in user."""
    user_id = str(payload["sub"])
    row = await (await db.execute("SELECT * FROM users WHERE user_id = ?;", (user_id,))).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Account not found.")

    display_name = req.displayName.strip() if req.displayName is not None else row["display_name"]
    if not display_name:
        raise HTTPException(status_code=400, detail="Display name cannot be empty.")
    driver_number = int(req.driverNumber) if req.driverNumber is not None else int(row["driver_number"] or 1)
    nationality = req.nationality.strip().upper()[:4] if req.nationality is not None else (row["nationality"] or "")
    bio = req.bio.strip()[:120] if req.bio is not None else (row["bio"] or "")
    accent_color = row["accent_color"] or "#ff2d20"
    if req.accentColor is not None:
        c = req.accentColor.strip()
        if not HEX_COLOR_RE.match(c):
            raise HTTPException(status_code=400, detail="accentColor must be a 6-digit hex color like #ff2d20.")
        accent_color = c

    await db.execute(
        """
        UPDATE users
        SET display_name = ?, driver_number = ?, nationality = ?, bio = ?, accent_color = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE user_id = ?;
        """,
        (display_name, driver_number, nationality, bio, accent_color, user_id),
    )
    await db.execute(
        "UPDATE career_profiles SET driver_name = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?;",
        (display_name, user_id),
    )
    await db.commit()

    updated = await (await db.execute("SELECT * FROM users WHERE user_id = ?;", (user_id,))).fetchone()
    return _row_to_user(updated)


@router.post("/api/auth/change-password")
async def change_password(
    req: ChangePasswordRequest,
    payload: dict = Depends(get_current_player_payload),
    db: aiosqlite.Connection = Depends(get_db),
):
    """Change password for the currently signed-in account."""
    user_id = str(payload["sub"])
    row = await (await db.execute("SELECT password_hash FROM users WHERE user_id = ?;", (user_id,))).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Account not found.")
    if not verify_password(req.currentPassword, row["password_hash"]):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")

    new_hash = hash_password(req.newPassword)
    await db.execute(
        "UPDATE users SET password_hash = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?;",
        (new_hash, user_id),
    )
    await db.commit()
    return {"success": True, "message": "Password updated successfully."}


@router.get("/api/profiles/leaderboard/top")
async def get_top_drivers_leaderboard(
    limit: int = 50,
    db: aiosqlite.Connection = Depends(get_db),
):
    """Return top registered drivers with full career & online rank stats for the Global Top Drivers board."""
    safe_limit = max(1, min(100, limit))
    cursor = await db.execute(
        """
        SELECT u.user_id, u.username, u.display_name, u.driver_number, u.nationality, u.accent_color,
               c.team_id, c.level, c.xp, c.stats_json
        FROM users u
        LEFT JOIN career_profiles c ON u.user_id = c.user_id
        ORDER BY COALESCE(c.level, 1) DESC, COALESCE(c.xp, 0) DESC
        LIMIT ?;
        """,
        (safe_limit,),
    )
    rows = await cursor.fetchall()
    drivers = []
    for r in rows:
        stats = {}
        if r["stats_json"]:
            try:
                stats = json.loads(r["stats_json"])
            except Exception:
                stats = {}
        garage = stats.get("garagePrefs") if isinstance(stats.get("garagePrefs"), dict) else {}
        rivalry = stats.get("rivalry") if isinstance(stats.get("rivalry"), dict) else {}
        drivers.append({
            "userId": r["user_id"],
            "username": r["username"],
            "displayName": r["display_name"],
            "driverNumber": int(r["driver_number"] or 1),
            "nationality": r["nationality"] or "",
            "accentColor": r["accent_color"] or "#ff2d20",
            "teamId": r["team_id"] or "scuderia",
            "level": int(r["level"] or 1),
            "wins": int(stats.get("wins", 0)),
            "podiums": int(stats.get("podiums", 0)),
            "racesCompleted": int(stats.get("racesCompleted", 0)),
            "drivenRacesCount": int(stats.get("drivenRacesCount", stats.get("racesCompleted", 0))),
            "championshipsWon": int(stats.get("championshipsWon", 0)),
            "driverOfTheDayCount": int(stats.get("driverOfTheDayCount", 0)),
            "fastestLapsCount": int(stats.get("fastestLapsCount", 0)),
            "cleanRacesCount": int(stats.get("cleanRacesCount", 0)),
            "polesCount": int(stats.get("polesCount", 0)),
            "totalPositionsGained": int(stats.get("totalPositionsGained", 0)),
            "difficultyScoreSum": float(stats.get("difficultyScoreSum", 0.0)),
            "rivalRaceWins": int(rivalry.get("playerRaceWins", 0)),
            "rivalRaceLosses": int(rivalry.get("rivalRaceWins", 0)),
            "recentForm": stats.get("recentForm")[-10:] if isinstance(stats.get("recentForm"), list) else [],
            "onlineElo": int(stats.get("onlineElo", 1000)),
            "safetyRating": int(stats.get("safetyRating", 85)),
            "customCode": str(garage.get("customCode") or ""),
            "helmet": garage.get("helmet") if isinstance(garage.get("helmet"), dict) else None,
        })
    return drivers


@router.get("/api/profiles/{username}", response_model=PublicProfileResponse)
async def get_public_profile(username: str, db: aiosqlite.Connection = Depends(get_db)):
    """Fetch a driver's public Superlicence & career stats by handle."""
    clean = username.strip().lower().lstrip("@")
    row = await (
        await db.execute("SELECT * FROM users WHERE LOWER(username) = ?;", (clean,))
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Driver profile not found.")

    user = _row_to_user(row)
    career = await _fetch_career_dict(db, user.userId)
    stats = (career or {}).get("stats") or {}
    achievements = stats.get("achievements") or {}
    garage_prefs = stats.get("garagePrefs") or {}

    rivalry = stats.get("rivalry") or {}
    recent_form = stats.get("recentForm") if isinstance(stats.get("recentForm"), list) else []

    return PublicProfileResponse(
        user=user,
        teamId=(career or {}).get("teamId", "scuderia"),
        level=int((career or {}).get("level", 1)),
        xp=int((career or {}).get("xp", 0)),
        wins=int(stats.get("wins", 0)),
        podiums=int(stats.get("podiums", 0)),
        racesCompleted=int(stats.get("racesCompleted", 0)),
        championshipsWon=int(stats.get("championshipsWon", 0)),
        driverOfTheDayCount=int(stats.get("driverOfTheDayCount", 0)),
        drivenRacesCount=int(stats.get("drivenRacesCount", stats.get("racesCompleted", 0))),
        fastestLapsCount=int(stats.get("fastestLapsCount", 0)),
        cleanRacesCount=int(stats.get("cleanRacesCount", 0)),
        polesCount=int(stats.get("polesCount", 0)),
        totalPositionsGained=int(stats.get("totalPositionsGained", 0)),
        difficultyScoreSum=float(stats.get("difficultyScoreSum", 0.0)),
        rivalRaceWins=int(rivalry.get("playerRaceWins", 0)),
        rivalRaceLosses=int(rivalry.get("rivalRaceWins", 0)),
        recentForm=recent_form[-10:],
        unlockedAchievementsCount=len(achievements) if isinstance(achievements, dict) else 0,
        favouriteChassis=str(garage_prefs.get("model") or "procedural"),
        customCode=str(garage_prefs.get("customCode") or ""),
        helmet=garage_prefs.get("helmet") if isinstance(garage_prefs.get("helmet"), dict) else None,
        onlineElo=int(stats.get("onlineElo", 1000)),
        onlineRaces=int(stats.get("onlineRaces", 0)),
        onlineWins=int(stats.get("onlineWins", 0)),
        safetyRating=int(stats.get("safetyRating", 85)),
    )
