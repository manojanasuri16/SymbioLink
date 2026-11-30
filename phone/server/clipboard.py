# Clipboard ops (0.6.x): clip.get / clip.set, mixed into handlers.Handlers.
#
# The work is native (_symbiolink.pyd clip_get / clip_set: CClipboard +
# CPlainText over RFs, the same store every S60 editor's Copy/Paste uses);
# this module only checks arguments and sizes. Plain Python 2.2.

CLIP_SET_MAX = 16384       # characters accepted by clip.set
CLIP_GET_MAX = 16384       # characters returned by clip.get (JSON <= 64 KB)


def _unicode(value):
    if type(value) is type(u''):
        return value
    try:
        return unicode(str(value), 'utf-8')
    except:
        return unicode(repr(value))


class Clipboard(object):
    CLIP_OPS = ('clip.get', 'clip.set')

    def _clip_fail(self, text):
        import handlers
        return handlers.Unsupported(text)

    def _clip_func(self, name):
        f = getattr(self.platform, name, None)
        if f is None:
            raise self._clip_fail('clipboard not available on this platform')
        return f

    def clip_caps(self):
        if getattr(self.platform, 'clip_get', None) is None:
            return {'state': 'unsupported', 'detail': 'no clipboard on this platform'}
        try:
            return self.platform.native_capability(
                'clip_get', None, 'CClipboard plain text (clip.get / clip.set)')
        except Exception, e:
            if getattr(self.platform, 'clip_get', None) is not None:
                return {'state': 'ok', 'detail': 'clip.get / clip.set'}
            return {'state': 'unsupported', 'detail': str(e)}

    def clip_get(self, args):
        text = _unicode(self._clip_func('clip_get')())
        out = {'ok': True, 'length': len(text)}
        if len(text) > CLIP_GET_MAX:
            text = text[:CLIP_GET_MAX]
            out['truncated'] = True
        out['text'] = text
        return out, None

    def clip_set(self, args):
        if not args.has_key('text'):
            raise self._clip_fail('clip.set needs text')
        text = _unicode(args.get('text') or u'')
        if len(text) > CLIP_SET_MAX:
            raise self._clip_fail('text too long (max %d characters)' % CLIP_SET_MAX)
        self._clip_func('clip_set')(text)
        return {'ok': True, 'length': len(text)}, None
