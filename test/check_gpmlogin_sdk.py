"""Verify the GPMLogin SDK surface required by the application."""
from gpmlogin import (
    BrowserType,
    GPMLoginClient,
    OSType,
    ProfileCreate,
    StartProfileOptions,
)


assert all((GPMLoginClient, ProfileCreate, StartProfileOptions, BrowserType, OSType))
print("GPMLOGIN_SDK_OK")
