"""/api/v1/auth/* and /api/v1/admin/users."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field

from ..config import Settings, get_settings
from ..db.engine import session_scope
from ..db.enums import Role
from ..db.models import User
from .dependencies import require_permission
from .permissions import Permission
from .principal import Principal
from .service import AuthService, InvalidCredentials, UserExists
from .tokens import AuthError

router = APIRouter(prefix="/api/v1")
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=20, max_length=512)


class UserOut(BaseModel):
    id: uuid.UUID
    username: str
    display_name: str | None
    role: str
    state_code: str | None
    district_code: str | None
    block_code: str | None
    asha_id: str | None
    is_active: bool
    last_login_at: datetime | None

    @classmethod
    def of(cls, user: User) -> "UserOut":
        return cls(
            id=user.id,
            username=user.username,
            display_name=user.display_name,
            role=user.role,
            state_code=user.state_code,
            district_code=user.district_code,
            block_code=user.block_code,
            asha_id=user.asha_id,
            is_active=user.is_active,
            last_login_at=user.last_login_at,
        )


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    refresh_token: str | None
    user: UserOut


class MeResponse(BaseModel):
    username: str
    role: str
    permissions: list[str]
    auth_method: str
    state_code: str | None
    district_code: str | None
    block_code: str | None
    asha_id: str | None


class CreateUserRequest(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    password: str = Field(min_length=1, max_length=256)
    role: Role
    display_name: str | None = Field(default=None, max_length=160)
    state_code: str | None = Field(default=None, max_length=8)
    district_code: str | None = Field(default=None, max_length=32)
    block_code: str | None = Field(default=None, max_length=32)
    asha_id: str | None = Field(default=None, max_length=64)


class UpdateUserRequest(BaseModel):
    is_active: bool


def _http(error: AuthError) -> HTTPException:
    headers = {"WWW-Authenticate": "Bearer"} if error.status_code == 401 else None
    return HTTPException(error.status_code, detail=error.detail, headers=headers)


def _token_response(pair, response: Response) -> TokenResponse:
    response.headers.update(NO_STORE)
    return TokenResponse(
        access_token=pair.access_token,
        expires_in=pair.expires_in,
        refresh_token=pair.refresh_token,
        user=UserOut.of(pair.user),
    )


@router.post("/auth/login", response_model=TokenResponse, tags=["auth"])
def login(
    body: LoginRequest,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenResponse:
    with session_scope(settings) as db:
        try:
            pair = AuthService(db, settings).login(body.username, body.password)
        except InvalidCredentials as error:
            raise _http(error) from error
        except AuthError as error:
            raise _http(error) from error
        return _token_response(pair, response)


@router.post("/auth/refresh", response_model=TokenResponse, tags=["auth"])
def refresh(
    body: RefreshRequest,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenResponse:
    with session_scope(settings) as db:
        try:
            pair = AuthService(db, settings).refresh(body.refresh_token)
        except AuthError as error:
            raise _http(error) from error
        return _token_response(pair, response)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT, tags=["auth"])
def logout(
    principal: Annotated[Principal, Depends(require_permission(Permission.AUTH_SELF))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    if principal.session_id is not None:
        with session_scope(settings) as db:
            AuthService(db, settings).logout(principal.session_id, principal=principal)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=NO_STORE)


@router.get("/auth/me", response_model=MeResponse, tags=["auth"])
def me(
    principal: Annotated[Principal, Depends(require_permission(Permission.AUTH_SELF))],
    response: Response,
) -> MeResponse:
    response.headers.update(NO_STORE)
    return MeResponse(
        username=principal.username,
        role=principal.role.value,
        permissions=sorted(p.value for p in principal.permissions),
        auth_method=principal.auth_method,
        state_code=principal.state_code,
        district_code=principal.district_code,
        block_code=principal.block_code,
        asha_id=principal.asha_id,
    )


@router.post(
    "/admin/users", response_model=UserOut, status_code=status.HTTP_201_CREATED, tags=["admin"]
)
def create_user(
    body: CreateUserRequest,
    principal: Annotated[Principal, Depends(require_permission(Permission.USERS_MANAGE))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> UserOut:
    with session_scope(settings) as db:
        try:
            user = AuthService(db, settings).create_user(
                username=body.username,
                password=body.password,
                role=body.role,
                display_name=body.display_name,
                state_code=body.state_code,
                district_code=body.district_code,
                block_code=body.block_code,
                asha_id=body.asha_id,
                actor=principal,
            )
        except UserExists as error:
            raise HTTPException(status.HTTP_409_CONFLICT, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(error)) from error
        return UserOut.of(user)


@router.get("/admin/users", response_model=list[UserOut], tags=["admin"])
def list_users(
    _: Annotated[Principal, Depends(require_permission(Permission.USERS_MANAGE))],
    settings: Annotated[Settings, Depends(get_settings)],
    limit: int = 50,
    offset: int = 0,
) -> list[UserOut]:
    with session_scope(settings) as db:
        return [UserOut.of(u) for u in AuthService(db, settings).list_users(limit=limit, offset=offset)]


@router.patch("/admin/users/{user_id}", response_model=UserOut, tags=["admin"])
def update_user(
    user_id: uuid.UUID,
    body: UpdateUserRequest,
    principal: Annotated[Principal, Depends(require_permission(Permission.USERS_MANAGE))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> UserOut:
    if principal.user_id == user_id and not body.is_active:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="you cannot deactivate yourself")
    with session_scope(settings) as db:
        try:
            user = AuthService(db, settings).set_active(user_id, body.is_active, actor=principal)
        except LookupError as error:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(error)) from error
        return UserOut.of(user)
