# Nokia 808 PureView (Symbian Belle, Symbian OS 10.1 / Symbian^3 family).
#
# 360x640 touch screen, no keypad. Physical keys (user guide "Keys and
# parts"): Call, Menu, End/Power under the screen; Volume/Zoom, Lock (slider)
# and Camera on the side. Scan codes are the S60 standard ones shared with
# the N79 (n79.KEYS); none was measured on an 808 yet. The lock slider is a
# switch with no documented scan code, so it is not offered. Touch goes
# through input.tap / input.swipe / input.touch, not keys.

import n79

KEYS = {}
for _name in ('call', 'menu', 'end', 'volup', 'voldown', 'focus', 'camera'):
    KEYS[_name] = n79.KEYS[_name]

DEVICE = n79.Device(
    name='808',
    model='Nokia 808 PureView',
    screen=(360, 640),
    touch=True,
    keys=KEYS,
    notes=[
        '360x640 touch screen, turns to 640x360; no keypad',
        'Touch injection: SimulateRawEvent EButton1Down/EPointerMove/'
        'EButton1Up, coordinates mapped through the screen rotation',
        'Firmware product code RM-807',
    ],
)


def matches(model_name):
    text = (model_name or '').lower()
    return text.find('808') >= 0 or text.find('rm-807') >= 0
