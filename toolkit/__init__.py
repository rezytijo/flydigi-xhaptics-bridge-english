"""X-Haptic Bridge Toolkit backend.

Modular replacement for the former PowerShell toolkit (X-Haptic-Bridge-Win2
v1.3.x). Every module is importable without side effects so it can be unit
tested offline; anything that touches the system goes through ``winapi`` or
``pwsh`` and can be monkeypatched.
"""

VERSION = "2.0.1"
APP_NAME = "X-Haptic Bridge Toolkit"
APP_SUBTITLE = "Universal Audio Haptics for XInput Controllers"
