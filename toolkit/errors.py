"""Turn technical failures into actionable, human readable messages.

Every result carries: title, message, action (what the user should do next),
action_id (a UI action the dashboard can offer as a button) and technical
(the original text, shown only in an expandable panel).
"""
import re

RULES = [
    # (regex on the technical text, title, message, action, action_id)
    (r"multiple instances of vhci",
     "Duplicate USB/IP host controller",
     "Windows has two USB/IP virtual host controllers, so the virtual controller cannot be attached.",
     "Select Fix Problem: the repair removes the extra controller (administrator rights needed).", "fix"),
    (r"usbip.*(winerror 2|filenotfound|not found|cannot find)|(winerror 2|filenotfound).*usbip|usb/ip client not found",
     "USB/IP client missing",
     "USB/IP Client could not be found.",
     "Select Fix Problem to repair the installation.", "fix"),
    (r"expected one app\.exe payload|payload.*found 0",
     "Bridge package incomplete",
     "The downloaded Bridge package could not be located after extraction. The installer has preserved the package and generated a diagnostic report.",
     "Open the diagnostic report, then run Fix Problem again.", "diagnostics"),
    (r"sha256 mismatch|hash mismatch",
     "Download rejected",
     "A downloaded installer did not match its expected fingerprint and was rejected for your safety.",
     "Check your connection or proxy and try again. Do not run the file manually.", "fix"),
    (r"unexpected download size|incomplete read|connection (reset|aborted)|urlopen error|timed out|getaddrinfo|10054|10060",
     "Download interrupted",
     "The download could not be completed.",
     "Check your internet connection and select Retry.", "fix"),
    (r"http error 40[34]",
     "Download source unavailable",
     "The official download source refused the request or the file was moved.",
     "Try again later or download the component from its official website.", "fix"),
    (r"winerror 5|access is denied|permissionerror|requires? (elevation|administrator)",
     "Administrator rights needed",
     "This action needs administrator rights.",
     "Select Restart as Administrator and try again.", "elevate"),
    (r"legacy usb/ip|usbip_vhci|test-?sign",
     "Old USB/IP driver detected",
     "An older USB/IP driver (usbip-win 0.3.x) is still installed and conflicts with USB/IP Win2.",
     "Open Uninstall, remove the legacy driver, then restart Windows.", "uninstall"),
    (r"slot.*(not connected|disconnected)|controller not connected|select the physical",
     "Controller not ready",
     "The selected controller is not connected or no controller has been selected.",
     "Connect your controller, then choose it on the Controllers page.", "controllers"),
    (r"listener|port 3241|address already in use|10048",
     "Bridge port busy",
     "Another program is already using the bridge port (3241).",
     "Stop the other bridge instance or restart Windows, then start again.", "diagnostics"),
    (r"engine.*(not found|missing|version)|xhaptics engine",
     "Flydigi Engine not ready",
     "Flydigi Engine is missing or is not the supported version (5.0.2.12).",
     "Select Fix Problem to install the supported version.", "fix"),
    (r"attach did not produce|virtual export missing|virtual device",
     "Virtual controller did not appear",
     "Windows did not create the virtual controller.",
     "Restart Windows (the USB/IP driver may need a reboot), then try again.", "diagnostics"),
    (r"reboot|restart windows|3010",
     "Restart required",
     "Windows must be restarted to finish installing a driver.",
     "Save your work and restart Windows.", "reboot"),
    (r"webview2",
     "WebView2 runtime missing",
     "The Microsoft Edge WebView2 Runtime is required for the dashboard.",
     "Install the Evergreen WebView2 Runtime from Microsoft, then reopen the app.", None),
]


def friendly(err, context=""):
    text = err if isinstance(err, str) else "%s: %s" % (type(err).__name__, err)
    probe = ("%s %s" % (context, text)).lower()
    for rx, title, msg, action, aid in RULES:
        if re.search(rx, probe):
            return {"title": title, "message": msg, "action": action, "action_id": aid, "technical": text}
    return {"title": "Something went wrong",
            "message": "The operation could not be completed.",
            "action": "Open Diagnostics and run a full check; the details below describe the failure.",
            "action_id": "diagnostics", "technical": text}
