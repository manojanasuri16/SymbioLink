"""Transports and discovery.

A transport is anything that gives us a byte stream to a phone:

- TcpTransport: Wi-Fi, straight to the PyS60 server on port 47020.
- SerialTransport: the USB cable. The N79 in "PC Suite" mode exposes USB
  CDC-ACM interfaces (/dev/ttyACM*); symbiolink_usb.exe on the phone relays one of them
  to the same server on 127.0.0.1:47020, so SL/1 frames are identical.
"""

import errno
import glob
import json
import os
import select
import socket
import termios
import time

ANNOUNCE_PORT = 47021
DEFAULT_PORT = 47020
ANNOUNCE_MAGIC = "symbiolink"
ANNOUNCE_MAGICS = ("symbiolink",)


class TcpTransport:
    """TCP to the phone server, one connection, blocking with a timeout."""

    def __init__(self, host, port=DEFAULT_PORT, timeout=8.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock = None

    def open(self):
        self.sock = socket.create_connection((self.host, self.port), self.timeout)
        self.sock.settimeout(self.timeout)
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        return self

    def settimeout(self, timeout):
        self.timeout = timeout
        if self.sock is not None:
            self.sock.settimeout(timeout)

    def recv(self, n):
        return self.sock.recv(n)

    def sendall(self, data):
        self.sock.sendall(data)

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc):
        self.close()
        return False


NOKIA_VENDOR = "0421"
USB_PERMISSION_HINT = (
    "permission denied on %s: add yourself to the serial group and log in "
    "again:  sudo usermod -aG uucp $USER   (Manjaro/Arch; 'dialout' on "
    "Debian/Ubuntu)"
)


class SerialTransport:
    """USB CDC-ACM tty in raw mode, stdlib only (os + termios + select).

    Same interface as TcpTransport. ``sock`` is the transport itself so code
    that does ``transport.sock.settimeout(None)`` or ``.shutdown()`` (the
    mirror's reader thread) works unchanged.
    """

    def __init__(self, path, timeout=8.0, baud=115200):
        self.path = path
        self.host = path
        self.port = 0
        self.timeout = timeout
        self.baud = baud
        self.fd = None
        self._wake_r = self._wake_w = None
        self.sock = None

    # -------------------------------------------------------------- open
    def open(self):
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except PermissionError:
            raise PermissionError(errno.EACCES, USB_PERMISSION_HINT % self.path)
        try:
            self._configure(fd)
        except termios.error:
            pass      # a pty or a tty that refuses some flags still works raw
        self.fd = fd
        self._wake_r, self._wake_w = os.pipe()
        self.sock = self
        self._drain()
        return self

    def _configure(self, fd):
        attrs = termios.tcgetattr(fd)
        iflag, oflag, cflag, lflag, ispeed, ospeed, cc = attrs
        iflag = 0
        oflag = 0
        lflag = 0
        cflag &= ~(termios.CSIZE | termios.PARENB | termios.CSTOPB)
        cflag |= termios.CS8 | termios.CREAD | termios.CLOCAL | termios.HUPCL
        if hasattr(termios, "CRTSCTS"):
            cflag &= ~termios.CRTSCTS
        speed = getattr(termios, "B%d" % self.baud, termios.B115200)
        cc = list(cc)
        cc[termios.VMIN] = 0
        cc[termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSANOW,
                          [iflag, oflag, cflag, lflag, speed, speed, cc])
        termios.tcflush(fd, termios.TCIOFLUSH)

    def _drain(self, quiet=0.25, limit=2.0):
        """Discard bytes left over from an earlier session (stale frames)."""
        end = time.time() + limit
        while time.time() < end:
            ready, _, _ = select.select([self.fd], [], [], quiet)
            if not ready:
                return
            try:
                if not os.read(self.fd, 65536):
                    return
            except OSError:
                return

    # ----------------------------------------------------- socket-alikes
    def settimeout(self, timeout):
        self.timeout = timeout

    def shutdown(self, how=None):
        """Wake a reader blocked in recv(); it then sees end of stream."""
        if self._wake_w is not None:
            try:
                os.write(self._wake_w, b"x")
            except OSError:
                pass

    def recv(self, n):
        if self.fd is None:
            return b""
        while True:
            ready, _, _ = select.select([self.fd, self._wake_r], [], [], self.timeout)
            if not ready:
                raise socket.timeout("serial read timed out")
            if self._wake_r in ready:
                return b""
            try:
                data = os.read(self.fd, n)
            except BlockingIOError:
                continue
            except OSError as exc:
                if exc.errno == errno.EIO:     # cable pulled / device gone
                    return b""
                raise
            if data:
                return data
            # readable but empty: the tty hung up
            return b""

    def sendall(self, data):
        view = memoryview(data)
        while len(view):
            _, ready, _ = select.select([], [self.fd], [], self.timeout)
            if not ready:
                raise socket.timeout("serial write timed out")
            try:
                sent = os.write(self.fd, view)
            except BlockingIOError:
                continue
            view = view[sent:]

    def close(self):
        for name in ("fd", "_wake_r", "_wake_w"):
            fd = getattr(self, name)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
                setattr(self, name, None)
        self.sock = None

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc):
        self.close()
        return False


def _usb_vendor(tty_name):
    """idVendor of the USB device behind /dev/<tty_name>, or None."""
    node = os.path.realpath("/sys/class/tty/%s/device" % tty_name)
    for _ in range(4):
        path = os.path.join(node, "idVendor")
        if os.path.exists(path):
            try:
                with open(path) as fh:
                    return fh.read().strip().lower()
            except OSError:
                return None
        node = os.path.dirname(node)
    return None


def find_usb_ports(vendor=NOKIA_VENDOR):
    """/dev/ttyACM* nodes whose USB parent is a Nokia (idVendor 0421)."""
    ports = []
    for dev in sorted(glob.glob("/dev/ttyACM*")):
        if _usb_vendor(os.path.basename(dev)) == vendor:
            ports.append(dev)
    return ports


class Announcement:
    """One phone seen by UDP discovery."""

    def __init__(self, host, info):
        self.host = host
        self.info = info

    @property
    def port(self):
        return int(self.info.get("port", DEFAULT_PORT))

    @property
    def label(self):
        name = self.info.get("name") or "symbian"
        model = self.info.get("model") or "?"
        return "%s (%s)" % (name, model)

    def __repr__(self):
        return "<Announcement %s:%d %s>" % (self.host, self.port, self.label)


def discover(seconds=2.0, port=ANNOUNCE_PORT):
    """Listen for phone announcements.

    The phone cannot learn a client's address (PyS60 has no getpeername, see
    docs/PYS60-NOTES-equivalent notes), so the phone broadcasts and the PC takes
    the address from the datagram itself.
    """
    found = []
    seen = set()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", port))
        sock.settimeout(0.25)
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                info = json.loads(data.decode("utf-8", "replace"))
            except ValueError:
                continue
            if info.get("magic") not in ANNOUNCE_MAGICS:
                continue
            key = (addr[0], info.get("port"))
            if key in seen:
                continue
            seen.add(key)
            found.append(Announcement(addr[0], info))
    finally:
        sock.close()
    return found


# ------------------------------------------------------------------ Bluetooth
BT_SERVICE_NAME = "SymbioLink"
BT_PROBE_CHANNELS = range(1, 13)


class BtTransport(TcpTransport):
    """Bluetooth RFCOMM (Linux/BlueZ: socket.AF_BLUETOOTH). The phone
    advertises an RFCOMM service named SymbioLink when Options > Bluetooth is
    on. The channel comes from the spec (bt:MAC/CH), the Wi-Fi announcement,
    the last one that worked, or a probe of channels 1-12 with hello."""

    def __init__(self, addr, channel=None, timeout=8.0):
        super().__init__(addr, 0, timeout)
        self.addr = addr.upper()
        self.channel = channel

    @classmethod
    def from_spec(cls, spec, timeout=8.0):
        body = spec[3:] if spec.startswith("bt:") else spec
        addr, _, chan = body.partition("/")
        if len(addr.split(":")) != 6:
            raise ValueError("Bluetooth address must look like bt:00:11:22:33:44:55[/CH]")
        return cls(addr, int(chan) if chan else None, timeout)

    def _connect(self, channel, timeout):
        if not hasattr(socket, "AF_BLUETOOTH"):
            raise OSError("this Python has no Bluetooth sockets (Linux/BlueZ only)")
        sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        sock.settimeout(timeout)
        try:
            sock.connect((self.addr, channel))
        except OSError:
            sock.close()
            raise
        return sock

    def open(self):
        if self.channel is None:
            self.channel = _bt_cached_channel(self.addr)
        if self.channel is not None:
            try:
                self.sock = self._connect(self.channel, self.timeout)
            except OSError:
                if not _bt_cached_channel(self.addr):
                    raise
                self.channel = None
        if self.channel is None:
            self.sock, self.channel = self._probe()
        self.sock.settimeout(self.timeout)
        _bt_remember_channel(self.addr, self.channel)
        return self

    def _probe(self):
        from . import proto
        errors = []
        for ch in BT_PROBE_CHANNELS:
            try:
                sock = self._connect(ch, 4.0)
            except OSError as exc:
                errors.append("%d: %s" % (ch, exc.strerror or exc))
                continue
            try:
                sock.sendall(proto.pack_json(proto.TYPE_REQ, 0x7FFFFFF0,
                                             {"op": "hello", "args": {"client": "probe",
                                                                      "proto": 1, "hello": 2}}))
                sock.settimeout(3.0)
                frame = proto.read_frame(sock)
                if frame.seq == 0x7FFFFFF0:
                    return sock, ch
            except (OSError, proto.ProtocolError) as exc:
                errors.append("%d: %s" % (ch, exc))
            sock.close()
        raise OSError("no SymbioLink RFCOMM service on %s (is Options > Bluetooth on "
                      "in the app, and the phone paired in the system Bluetooth "
                      "settings?): %s" % (self.addr, "; ".join(errors[:4])))


def _bt_state_file():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "symbiolink", "bt.json")


def _bt_cached_channel(addr):
    try:
        with open(_bt_state_file(), "r", encoding="utf-8") as fh:
            return int(json.load(fh).get(addr.upper()))
    except (OSError, ValueError, TypeError):
        return None


def _bt_remember_channel(addr, channel):
    path = _bt_state_file()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    if data.get(addr.upper()) == channel:
        return
    data[addr.upper()] = channel
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
    except OSError:
        pass


def bt_known_devices():
    """[(MAC, name)] BlueZ knows (paired or seen), via bluetoothctl. No
    inquiry scan: pair the phone in the system Bluetooth settings first."""
    import shutil
    import subprocess
    if not shutil.which("bluetoothctl"):
        return []
    try:
        out = subprocess.run(["bluetoothctl", "devices"], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for line in out.splitlines():
        parts = line.split(" ", 2)
        if len(parts) >= 2 and parts[0] == "Device" and len(parts[1].split(":")) == 6:
            found.append((parts[1].upper(), parts[2] if len(parts) > 2 else ""))
    return found


# ---------------------------------------------------------- USB via libusb
USB_NOKIA = 0x0421
CDC_COMM, CDC_DATA = 0x02, 0x0A
ACM_SUBCLASS, ACM_VENDOR_PROTO = 0x02, 0xFF
CDC_SET_LINE_CODING, CDC_SET_CONTROL_LINE_STATE = 0x20, 0x22


def _usb_core():
    try:
        import usb.core
        import usb.util
    except ImportError:
        raise OSError("the libusb transport needs pyusb: pip install 'symbiolink[usb]' "
                      "(and libusb; on Windows bind WinUSB with Zadig, see README)")
    return usb


def _usb_find(usb):
    """All Nokia devices; uses the libusb DLL from the libusb-package wheel
    when it is installed (Windows/macOS have no system libusb by default)."""
    backend = None
    try:
        import libusb_package
        backend = libusb_package.get_libusb1_backend()
    except Exception:  # noqa: BLE001 - optional
        backend = None
    if backend is not None:
        return list(usb.core.find(find_all=True, idVendor=USB_NOKIA, backend=backend))
    return list(usb.core.find(find_all=True, idVendor=USB_NOKIA))


def _acm_pairs(dev, usb):
    """[(comm iface, data iface, data alt)] of the phone's vendor-protocol
    ACM ports (the one symbiolink_usb.exe opens), best first."""
    try:
        cfg = dev.get_active_configuration()
    except usb.core.USBError:
        dev.set_configuration()
        cfg = dev.get_active_configuration()
    ifaces = {}
    for intf in cfg:
        ifaces.setdefault(intf.bInterfaceNumber, []).append(intf)
    pairs = []
    for num in sorted(ifaces):
        comm = ifaces[num][0]
        if (comm.bInterfaceClass, comm.bInterfaceSubClass) != (CDC_COMM, ACM_SUBCLASS):
            continue
        for data in ifaces.get(num + 1, []):
            if data.bInterfaceClass == CDC_DATA and data.bNumEndpoints >= 2:
                rank = 0 if comm.bInterfaceProtocol == ACM_VENDOR_PROTO else 1
                pairs.append((rank, num, num + 1, data.bAlternateSetting))
                break
    pairs.sort()
    return [(c, d, a) for _, c, d, a in pairs if _ == 0] or \
           [(c, d, a) for _, c, d, a in pairs]


def find_usblib_devices():
    """['BUS-ADDR'] of Nokia phones visible to libusb with a usable ACM port."""
    try:
        usb = _usb_core()
    except OSError:
        return []
    out = []
    try:
        devs = _usb_find(usb)
    except usb.core.NoBackendError:
        return []
    for dev in devs:
        out.append("%d-%d" % (dev.bus, dev.address))
    return out


class UsbLibTransport:
    """The cable through libusb: claims the phone's vendor-protocol CDC-ACM
    interface pair (N79: 3/4, N82: 12/13) and moves SL/1 bytes over its bulk
    endpoints, so no serial driver or udev rule is needed. Raises DTR/RTS on
    open and drops them on close, which is what ends the session in
    symbiolink_usb.exe (as closing /dev/ttyACM* does on Linux).

    where: None (first phone), "BUS-ADDR", or "BUS-ADDR:IFACE".
    Untested on Windows and macOS (see README)."""

    POLL = 0.25

    def __init__(self, where=None, timeout=8.0):
        self.where = where
        self.timeout = timeout
        self.host = "usblib" + (":" + where if where else "")
        self.port = 0
        self.dev = None
        self.sock = None
        self._stop = False
        self._detached = []
        self._buf = b""

    def open(self):
        usb = self._usb = _usb_core()
        want_bus = want_addr = want_if = None
        if self.where:
            loc, _, iface = self.where.partition(":")
            bus, _, addr = loc.partition("-")
            want_bus, want_addr = int(bus), int(addr)
            want_if = int(iface) if iface else None
        try:
            devs = _usb_find(usb)
        except usb.core.NoBackendError:
            raise OSError("pyusb found no libusb backend: install libusb-1.0")
        devs = [d for d in devs if want_bus is None or (d.bus, d.address) == (want_bus, want_addr)]
        if not devs:
            raise OSError("no Nokia phone on USB (idVendor 0421) visible to libusb")
        dev = devs[0]
        pairs = _acm_pairs(dev, usb)
        if want_if is not None:
            pairs = [p for p in pairs if p[0] == want_if]
        if not pairs:
            raise OSError("the phone shows no CDC-ACM data port (pick PC Suite mode)")
        comm, data, alt = pairs[0]
        for num in (comm, data):
            try:
                if dev.is_kernel_driver_active(num):
                    dev.detach_kernel_driver(num)
                    self._detached.append(num)
            except (NotImplementedError, usb.core.USBError):
                pass          # Windows/macOS: no kernel driver to detach
            try:
                usb.util.claim_interface(dev, num)
            except usb.core.USBError as exc:
                self._release(dev)
                if getattr(exc, "errno", None) == errno.EACCES:
                    raise PermissionError(errno.EACCES, "no access to the USB device: "
                                          "Linux needs the udev rule (symdb setup-udev), "
                                          "Windows WinUSB via Zadig")
                raise OSError("cannot claim USB interface %d: %s" % (num, exc))
        try:
            dev.set_interface_altsetting(interface=data, alternate_setting=alt)
        except usb.core.USBError:
            pass
        intf = dev.get_active_configuration()[(data, alt)]
        self.ep_in = usb.util.find_descriptor(
            intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress)
            == usb.util.ENDPOINT_IN)
        self.ep_out = usb.util.find_descriptor(
            intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress)
            == usb.util.ENDPOINT_OUT)
        if self.ep_in is None or self.ep_out is None:
            self._release(dev)
            raise OSError("USB interface %d has no bulk endpoints" % data)
        self.dev, self.comm, self.data = dev, comm, data
        self._control(True)
        self.path = "usblib:%d-%d:%d" % (dev.bus, dev.address, comm)
        self.sock = self
        self._drain()
        return self

    def _control(self, up):
        """SET_LINE_CODING 115200 8N1 + SET_CONTROL_LINE_STATE DTR|RTS (or 0).
        Best effort: without it the relay still relays, it just cannot see
        the end of a session."""
        try:
            if up:
                self.dev.ctrl_transfer(0x21, CDC_SET_LINE_CODING, 0, self.comm,
                                       bytes([0x00, 0xC2, 0x01, 0x00, 0, 0, 8]), 1000)
            self.dev.ctrl_transfer(0x21, CDC_SET_CONTROL_LINE_STATE, 3 if up else 0,
                                   self.comm, None, 1000)
        except Exception:  # noqa: BLE001 - optional
            pass

    def _drain(self, limit=0.5):
        end = time.time() + limit
        while time.time() < end:
            try:
                if not self.ep_in.read(4096, 100):
                    return
            except Exception:  # noqa: BLE001 - timeout: nothing stale
                return

    def settimeout(self, timeout):
        self.timeout = timeout

    def shutdown(self, how=None):
        self._stop = True

    def recv(self, n):
        if self._buf:
            out, self._buf = self._buf[:n], self._buf[n:]
            return out
        if self.dev is None or self._stop:
            return b""
        usb = self._usb
        deadline = None if self.timeout is None else time.time() + self.timeout
        while not self._stop:
            wait = self.POLL if deadline is None else max(0.01, min(self.POLL, deadline - time.time()))
            try:
                block = bytes(self.ep_in.read(max(n, 4096), int(wait * 1000)))
            except usb.core.USBTimeoutError:
                block = None
            except usb.core.USBError as exc:
                if getattr(exc, "errno", None) in (errno.ETIMEDOUT, None) and "timeout" in str(exc).lower():
                    block = None
                else:
                    return b""         # unplugged
            if block:
                out, self._buf = block[:n], block[n:]
                return out
            if deadline is not None and time.time() >= deadline:
                raise socket.timeout("USB read timed out")
        return b""

    def sendall(self, data):
        view = memoryview(bytes(data))
        while len(view):
            ms = 0 if self.timeout is None else int(self.timeout * 1000)
            try:
                sent = self.ep_out.write(view[:16384].tobytes(), ms)
            except self._usb.core.USBTimeoutError:
                raise socket.timeout("USB write timed out")
            view = view[sent:]

    def _release(self, dev):
        usb = self._usb
        for num in (getattr(self, "comm", None), getattr(self, "data", None)):
            if num is None:
                continue
            try:
                usb.util.release_interface(dev, num)
            except Exception:  # noqa: BLE001
                pass
        for num in self._detached:
            try:
                dev.attach_kernel_driver(num)
            except Exception:  # noqa: BLE001
                pass
        self._detached = []
        try:
            usb.util.dispose_resources(dev)
        except Exception:  # noqa: BLE001
            pass

    def close(self):
        if self.dev is not None:
            self._control(False)
            self._release(self.dev)
            self.dev = None
        self.sock = None

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc):
        self.close()
        return False
