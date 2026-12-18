from pydantic_settings import BaseSettings, SettingsConfigDict


class PasswordAuthSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # The one switch. Off means no route, no startup work, and no `password` in the sign-in methods.
    password_auth_enabled: bool = True
    # Lets people create their own member account from the login screen. Ignored when the switch
    # above is off.
    password_signup_enabled: bool = True
    # Both or neither. Together they create the first admin at startup.
    initial_admin_email: str | None = None
    initial_admin_password: str | None = None
