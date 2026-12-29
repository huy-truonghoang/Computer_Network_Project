"""Shared friendly application names and exact display aliases across Agent, Server, and UI."""

APP_FRIENDLY_NAMES: dict[str, str] = {
    "msedge.exe": "Microsoft Edge",
    "chrome.exe": "Google Chrome",
    "firefox.exe": "Firefox",
    "notepad.exe": "Notepad",
    "mspaint.exe": "Paint",
    "wordpad.exe": "WordPad",
    "calc.exe": "Máy tính",
    "calculator.exe": "Máy tính",
    "calculatorapp.exe": "Máy tính",
    "windowscamera.exe": "Camera",
    "photos.exe": "Ảnh",
    "microsoft.photos.exe": "Ảnh",
    "snippingtool.exe": "Chụp màn hình",
    "mines.exe": "Mines (Dò mìn)",
    "code.exe": "Visual Studio Code",
    "winword.exe": "Microsoft Word",
    "excel.exe": "Microsoft Excel",
    "powerpnt.exe": "Microsoft PowerPoint",
    "zalo.exe": "Zalo",
    "discord.exe": "Discord",
    "zoom.exe": "Zoom",
    "teams.exe": "Microsoft Teams",
    "ms-teams.exe": "Microsoft Teams",
    "robloxplayerbeta.exe": "Roblox",
    "vlc.exe": "VLC Media Player",
    "cmd.exe": "Command Prompt",
    "powershell.exe": "PowerShell",
    "windowsterminal.exe": "Windows Terminal",
}

DISPLAY_NAME_ALIASES: dict[str, str] = {
    "mine-finding puzzle": "Mines (Dò mìn)",
    "microsoft edge": "Microsoft Edge",
    "windows camera": "Camera",
    "windows calculator": "Máy tính",
}


def friendly_app_name(
    process_name: str | None,
    display_name: str | None = None,
    *,
    fallback_stem: bool = False,
) -> str:
    """Return a consistent friendly label without guessing unknown apps."""
    raw_proc = (process_name or "").strip()
    raw_disp = (display_name or "").strip()
    low_proc = raw_proc.lower()
    if low_proc in APP_FRIENDLY_NAMES:
        return APP_FRIENDLY_NAMES[low_proc]
    low_disp = raw_disp.lower()
    if low_disp in DISPLAY_NAME_ALIASES:
        return DISPLAY_NAME_ALIASES[low_disp]
    if raw_disp and low_disp != low_proc:
        return raw_disp[:120]
    if fallback_stem and low_proc.endswith(".exe"):
        stem = raw_proc[:-4].replace("_", " ").replace("-", " ").strip()
        return (stem.title() if stem else raw_proc)[:120]
    return raw_proc or raw_disp or "Không rõ"
