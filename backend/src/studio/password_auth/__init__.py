"""Submodules are imported inside `install`, not here: `database/tables/__init__.py` imports
`password_auth.tables`, which runs this file while `studio.database.tables` is still loading."""

from fastapi import FastAPI


def install(app: FastAPI) -> None:
    from studio.password_auth.bootstrap import apply_initial_admin
    from studio.password_auth.router import router, users_router
    from studio.password_auth.service import TooManyAttempts, too_many_attempts
    from studio.password_auth.settings import PasswordAuthSettings

    settings = PasswordAuthSettings()
    if not settings.password_auth_enabled:
        return
    app.add_exception_handler(TooManyAttempts, too_many_attempts)
    app.state.sign_in_methods.append("password")
    app.state.startup_hooks.append(apply_initial_admin)
    app.include_router(router)
    app.include_router(users_router)
    if settings.password_signup_enabled:
        app.state.signup_methods.append("password")
