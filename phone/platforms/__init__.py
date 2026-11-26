# Platform adapters. One module per Symbian generation; the server picks one at
# start-up and never branches on the OS version itself.

import s60v3

PLATFORMS = {
    's60v3': s60v3.S60v3Platform,
}

# S60 3rd Edition is the only adapter with code today. S60 5th Edition and
# Symbian^3 are planned: same API family, different screen/touch handling.
DEFAULT = s60v3.S60v3Platform


def get(name='s60v3'):
    return PLATFORMS.get(name, DEFAULT)
