# Nokia N79 (S60 3rd Edition FP2, Symbian OS 9.3) - the reference device.
#
# A profile is data, never behaviour: the server asks the platform adapter for
# what the device can do, and this file only describes the hardware. Key names
# are PyS60 key_codes attribute names so nothing has to be imported here (this
# module has to stay importable on a PC for tests).
#
# KEYS maps the SL/1 `input.key` names to (scan code, key code). Scan codes are
# the standard EStdKey* values from e32keys.h (what RWsSession::SimulateRawEvent
# takes; the window server derives the key code itself), key codes are the
# EKey* values (ENonCharacterKeyBase 0xF800 + offset) for reference and for
# SimulateKeyEvent. Digits, star and hash use their ASCII scan codes as on every
# S60 3rd Ed phone keypad.


class Device(object):
    def __init__(self, name, model, screen, touch, keys, notes=None):
        self.name = name
        self.model = model
        self.screen = screen
        self.touch = touch
        self.keys = keys
        self.notes = notes or []


KEYS = {
    # name:        (scan code, key code)
    'up':          (0x10, 0xF809),   # EStdKeyUpArrow / EKeyUpArrow
    'down':        (0x11, 0xF80A),   # EStdKeyDownArrow / EKeyDownArrow
    'left':        (0x0E, 0xF807),   # EStdKeyLeftArrow / EKeyLeftArrow
    'right':       (0x0F, 0xF808),   # EStdKeyRightArrow / EKeyRightArrow
    'select':      (0xA7, 0xF845),   # EStdKeyDevice3 / EKeyDevice3 (centre key)
    'lsk':         (0xA4, 0xF842),   # EStdKeyDevice0 / EKeyDevice0
    'rsk':         (0xA5, 0xF843),   # EStdKeyDevice1 / EKeyDevice1
    'call':        (0xC4, 0xF862),   # EStdKeyYes / EKeyYes (green)
    'end':         (0xC5, 0xF863),   # EStdKeyNo / EKeyNo (red)
    'menu':        (0xB4, 0xF852),   # EStdKeyApplication0 / EKeyApplication0
    'clear':       (0x01, 0x0008),   # EStdKeyBackspace / EKeyBackspace (C key)
    'backspace':   (0x01, 0x0008),
    '0': (0x30, 0x30), '1': (0x31, 0x31), '2': (0x32, 0x32),
    '3': (0x33, 0x33), '4': (0x34, 0x34), '5': (0x35, 0x35),
    '6': (0x36, 0x36), '7': (0x37, 0x37), '8': (0x38, 0x38),
    '9': (0x39, 0x39),
    'star':        (0x2A, 0x2A),     # '*'
    'hash':        (0x7F, 0x23),     # EStdKeyHash, code '#'
    # Side keys (0.7.0). Camera half/full press measured on the N79 with
    # RetroKeyTest (0xE2/0xE3); volume keys are the e32keys.h standard codes.
    'volup':       (0xA2, 0xF840),   # EStdKeyIncVolume / EKeyIncVolume
    'voldown':     (0xA3, 0xF841),   # EStdKeyDecVolume / EKeyDecVolume
    'focus':       (0xE2, 0xF880),   # EStdKeyApplication19: camera key half press
    'camera':      (0xE3, 0xF881),   # EStdKeyApplication1A: camera key full press
}


DEVICE = Device(
    name='n79',
    model='Nokia N79',
    screen=(240, 320),
    touch=False,
    keys=KEYS,
    notes=[
        '240x320 screen, physical keypad, no touch',
        'Screen capture: CWsScreenDevice::CopyScreenToBitmap has no capability '
        'requirement in the S60 9.3 policy tables',
        'Key injection: SimulateRawEvent needs SwEvent (system capability), '
        'self-signed works on an Open4All phone',
    ],
)
