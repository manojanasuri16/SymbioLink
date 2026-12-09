# Device profiles. Add a module here when a new model needs its own screen or
# key mapping; nothing else in the project needs changing.

import n79
import n808

PROFILES = {
    'n79': n79.DEVICE,
    'n808': n808.DEVICE,
}

DEFAULT = n79.DEVICE


def for_model(model_name):
    """Pick a profile by model string, falling back to the reference device."""
    text = (model_name or '').lower()
    for key in PROFILES.keys():
        profile = PROFILES[key]
        if profile.name in text or profile.model.lower() in text:
            return profile
    return DEFAULT
