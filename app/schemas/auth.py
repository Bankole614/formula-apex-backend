from typing import Any, Dict, Optional
from pydantic import BaseModel, Field


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=24)
    password: str = Field(..., min_length=6, max_length=128)
    displayName: Optional[str] = Field(default=None, max_length=32)
    driverNumber: Optional[int] = Field(default=1, ge=1, le=99)
    nationality: Optional[str] = Field(default="", max_length=4)
    guestUserId: Optional[str] = Field(default=None, max_length=64)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=32)
    password: str = Field(..., min_length=1, max_length=128)


class ProfileUpdateRequest(BaseModel):
    displayName: Optional[str] = Field(default=None, min_length=1, max_length=32)
    driverNumber: Optional[int] = Field(default=None, ge=1, le=99)
    nationality: Optional[str] = Field(default=None, max_length=4)
    bio: Optional[str] = Field(default=None, max_length=120)
    accentColor: Optional[str] = Field(default=None, max_length=16)


class ChangePasswordRequest(BaseModel):
    currentPassword: str = Field(..., min_length=1, max_length=128)
    newPassword: str = Field(..., min_length=6, max_length=128)


class UserProfileOut(BaseModel):
    userId: str
    username: str
    displayName: str
    driverNumber: int = 1
    nationality: str = ""
    bio: str = ""
    accentColor: str = "#ff2d20"
    createdAt: Optional[str] = None


class AuthResponse(BaseModel):
    token: str
    tokenType: str = "Bearer"
    user: UserProfileOut
    career: Optional[Dict[str, Any]] = None


class PublicProfileResponse(BaseModel):
    user: UserProfileOut
    teamId: str = "scuderia"
    level: int = 1
    xp: int = 0
    wins: int = 0
    podiums: int = 0
    racesCompleted: int = 0
    championshipsWon: int = 0
    driverOfTheDayCount: int = 0
    drivenRacesCount: int = 0
    fastestLapsCount: int = 0
    cleanRacesCount: int = 0
    polesCount: int = 0
    totalPositionsGained: int = 0
    difficultyScoreSum: float = 0.0
    rivalRaceWins: int = 0
    rivalRaceLosses: int = 0
    recentForm: list = Field(default_factory=list)
    unlockedAchievementsCount: int = 0
    favouriteChassis: str = "procedural"
    customCode: str = ""
    helmet: Optional[Dict[str, Any]] = None
    onlineElo: int = 1000
    onlineRaces: int = 0
    onlineWins: int = 0
    safetyRating: int = 85
