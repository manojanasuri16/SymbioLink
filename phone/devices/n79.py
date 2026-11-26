# Nokia N79 (S60 3rd Edition FP2, Symbian OS 9.3) - the reference device.
#
# A profile is data, never behaviour: the server asks the platform adapter for
# what the device can do, and this file only describes the hardware. Key names
# are PyS60 key_codes attribute names so nothing has to be imported here (this
# module has to stay importable on a PC for tests).


class Device(object):
    def __init__(self, name, model, screen, touch, keys, notes=None):
        self.name = name
        self.model = model
        self.screen = screen
        self.touch = touch
        self.keys = keys
        self.notes = notes or []


DEVICE = Device(
    name='n79',
    model='Nokia N79',
    screen=(240, 320),
    touch=False,
    keys={
        # PC key        -> PyS60 key_codes name (Phase 3 input injection)
        'Up':            'EKeyUpArrow',
        'Down':          'EKeyDownArrow',
        'Left':          'EKeyLeftArrow',
        'Right':         'EKeyRightArrow',
        'Return':        'EKeySelect',
        'Escape':        'EKeyBackspace',
        'F1':            'EKeyLeftSoftkey',
        'F2':            'EKeyRightSoftkey',
        'F3':            'EKeyMenu',
        'F4':            'EKeySend',
        'F5':            'EKeyEnd',
        'F6':            'EKeyClear',
        '0': 'EKey0', '1': 'EKey1', '2': 'EKey2', '3': 'EKey3', '4': 'EKey4',
        '5': 'EKey5', '6': 'EKey6', '7': 'EKey7', '8': 'EKey8', '9': 'EKey9',
        '*': 'EKeyStar', '#': 'EKeyHash',
    },
    notes=[
        '240x320 screen, physical keypad, no touch',
        'Screen capture: CWsScreenDevice::CopyScreenToBitmap has no capability '
        'requirement in the S60 9.3 policy tables',
        'Key injection needs SwEvent (system capability): patched phone or dev cert',
    ],
)
