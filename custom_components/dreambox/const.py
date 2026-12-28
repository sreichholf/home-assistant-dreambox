ATTR_MEDIA_DESCRIPTION = "media_description"
ATTR_MEDIA_END_TIME = "media_end_time"
ATTR_MEDIA_START_TIME = "media_start_time"

CONF_PLAY_PAUSE_TOGGLE = "play_pause_toggle"

DEFAULT_NAME = "Dreambox"
DEFAULT_PLAY_PAUSE_TOGGLE = False
DEFAULT_PORT = 80
DEFAULT_SSL = False
DEFAULT_USERNAME = "root"
DEFAULT_PASSWORD = "dreambox"
DEFAULT_PICON_PATH = ""

DOMAIN = "dreambox"

PLATFORMS = [
    "button",
    "calendar",
    "media_player",
    "notify",
    "remote",
    "sensor",
]

# Power states accepted by the web interface at /web/powerstate.
# DreamboxApi only defines the ones it uses itself (toggle, wakeup, standby);
# but newstate is passed through verbatim, so the remaining states work too.
POWER_DEEP_STANDBY = 1
POWER_REBOOT = 2
POWER_RESTART_GUI = 3
