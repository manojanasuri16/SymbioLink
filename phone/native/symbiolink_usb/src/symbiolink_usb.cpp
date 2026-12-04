// symbiolink_usb.exe - USB cable transport for SymbioLink.
//
// Relays bytes between the USB CDC-ACM serial port (what the PC sees as
// /dev/ttyACM*) and the PyS60 device server on TCP 127.0.0.1:47020. The SL/1
// protocol passes through untouched, so the server does not know whether a
// client came over Wi-Fi or the cable.
//
//  - loads ECACM and opens the first ACM::n port that works (logs every try)
//  - on the first serial bytes it connects to the server, then pumps both
//    directions with two active objects (each RunL writes what it read to the
//    other side before re-arming, which is the flow control)
//  - TCP drop: socket closed, reconnected on the next serial bytes
//  - serial error (cable out, mode change): port closed, reopened every 2 s
//  - single instance via a global mutex
//  - session token (0.6.0): SymbioLink starts the relay with a per-install
//    token on the command line; the first frame of every TCP session is
//    REQ {"op":"link.relay","args":{"token":...}} (seq 0, no reply), which
//    tells the server this session came over the cable (trusted, no
//    pairing). Without a token (older app) nothing extra is sent.
//  - PC presence (0.6.2): the PC raises DTR/RTS while it holds the tty open.
//    Serial bytes read while both are low are leftovers (a PC program that
//    wrote and went away, or data queued before the relay opened the port):
//    they are held up to ~1 s in case the signal change is late, then dropped.
//    Nothing is written to the serial port while the signals are low; the TCP
//    session and every buffered byte are dropped when they fall, and serial
//    writes are asynchronous with a timeout so a DTR drop can cancel them.
//    Before 0.6.2 a fresh relay forwarded stale bytes, the replies blocked in
//    10 s writes nobody read, and the next PC session got the old replies
//    (and the N82 rebooted once when the PC opened the port during such a
//    pending write).
//  - stays up while the app or symbiolinkd (which also serves 127.0.0.1)
//    runs; stops when neither does
//  - log: E:\symbiolink_usb_log.txt, else C:\Data\symbiolink_usb_log.txt
//
// UID3 0xE7A3D5F8 (UIDS.md).

#include <e32base.h>
#include <e32std.h>
#include <f32file.h>
#include <c32comm.h>
#include <es_sock.h>
#include <es_enum.h>
#include <in_sock.h>

_LIT(KMutexName, "symbiolink_usb_E7A3D5F8");
_LIT(KCsy, "ECACM");
_LIT(KLog1, "E:\\symbiolink_usb_log.txt");
_LIT(KLog2, "C:\\Data\\symbiolink_usb_log.txt");
_LIT8(KVersion, "symbiolink_usb 0.6.6");

static RFs* gFs = NULL;
static TBuf8<64> gToken;        // hex, from the command line; empty = none
const TInt KDefaultPort = 47020;
// The app's TCP port: 47020 unless the user set another in SymbioLink
// (Options > Port), which writes it to this file.
_LIT(KPortFile, "C:\\Data\\symbiolink_port.txt");

static TInt ServerPort()
{
    TInt port = KDefaultPort;
    if (!gFs)
        return port;
    RFile f;
    if (f.Open(*gFs, KPortFile, EFileRead | EFileShareReadersOnly) != KErrNone)
        return port;
    TBuf8<16> buf;
    if (f.Read(buf) == KErrNone) {
        TLex8 lex(buf);
        lex.SkipSpace();
        TInt v = 0;
        if (lex.Val(v) == KErrNone && v >= 1024 && v <= 65535)
            port = v;
    }
    f.Close();
    return port;
}
const TInt KRetryUs = 2000000;
const TInt KBufLen = 2048;
const TInt KSerialWriteTimeoutUs = 5000000;
const TInt KHoldCheckUs = 300000;     // re-check DTR for held bytes every 0.3 s
const TInt KHoldChecks = 4;           // ... this often, then drop them
const TUint KPcSignals = KSignalDTR | KSignalRTS;

// ------------------------------------------------------------------ logging
static TInt gLogChoice = -1;   // -1 unknown, 0 = E:, 1 = C:\Data

static TInt AppendTo(const TDesC& aPath, const TDesC8& aLine)
{
    RFile f;
    TInt err = f.Open(*gFs, aPath, EFileWrite | EFileShareAny);
    if (err == KErrNotFound)
        err = f.Create(*gFs, aPath, EFileWrite | EFileShareAny);
    if (err != KErrNone)
        return err;
    TInt pos = 0;
    f.Seek(ESeekEnd, pos);
    err = f.Write(aLine);
    f.Close();
    return err;
}

static void Log(TRefByValue<const TDesC8> aFmt, ...)
{
    if (gFs == NULL)
        return;
    TBuf8<256> line;
    TTime now;
    now.HomeTime();
    TDateTime dt = now.DateTime();
    line.Format(_L8("%02d:%02d:%02d "), dt.Hour(), dt.Minute(), dt.Second());
    VA_LIST list;
    VA_START(list, aFmt);
    TBuf8<220> body;
    body.AppendFormatList(aFmt, list);
    VA_END(list);
    line.Append(body.Left(Min(body.Length(), line.MaxLength() - line.Length() - 2)));
    line.Append(_L8("\r\n"));
    if (gLogChoice != 1 && AppendTo(KLog1, line) == KErrNone) {
        gLogChoice = 0;
        return;
    }
    if (AppendTo(KLog2, line) == KErrNone)
        gLogChoice = 1;
}

// ---------------------------------------------------- SL/1 relay preamble
static TUint32 Crc32(const TDesC8& aData)
{
    TUint32 crc = 0xFFFFFFFFu;
    for (TInt i = 0; i < aData.Length(); i++) {
        crc ^= aData[i];
        for (TInt k = 0; k < 8; k++)
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return ~crc;
}

static void PutU32(TDes8& aBuf, TUint32 aValue)
{
    aBuf.Append((TUint8)((aValue >> 24) & 0xFF));
    aBuf.Append((TUint8)((aValue >> 16) & 0xFF));
    aBuf.Append((TUint8)((aValue >> 8) & 0xFF));
    aBuf.Append((TUint8)(aValue & 0xFF));
}

static void ReadToken()
{
    TInt len = User::CommandLineLength();
    if (len <= 0 || len > 64)
        return;
    TBuf<64> cmd;
    User::CommandLine(cmd);
    cmd.Trim();
    for (TInt i = 0; i < cmd.Length(); i++) {
        TChar c = cmd[i];
        if (!c.IsHexDigit())
            return;
    }
    gToken.Copy(cmd);
}

class CRelay;

// --------------------------------------------------------- serial reader AO
class CSerialReader : public CActive
{
public:
    CSerialReader(CRelay& aRelay) : CActive(EPriorityStandard), iRelay(aRelay)
        { CActiveScheduler::Add(this); }
    ~CSerialReader() { Cancel(); }
    void Start(RComm* aPort) { iPort = aPort; iBuf.Zero(); iPort->ReadOneOrMore(iStatus, iBuf); SetActive(); }
    TBuf8<KBufLen> iBuf;
private:
    void RunL();
    void DoCancel() { if (iPort) iPort->ReadCancel(); }
    CRelay& iRelay;
    RComm* iPort;
};

// --------------------------------------------------------- socket reader AO
class CSockReader : public CActive
{
public:
    CSockReader(CRelay& aRelay) : CActive(EPriorityStandard), iRelay(aRelay)
        { CActiveScheduler::Add(this); }
    ~CSockReader() { Cancel(); }
    void Start(RSocket* aSock) { iSock = aSock; iBuf.Zero(); iSock->RecvOneOrMore(iBuf, 0, iStatus, iLen); SetActive(); }
    TBuf8<KBufLen> iBuf;
private:
    void RunL();
    void DoCancel() { if (iSock) iSock->CancelRecv(); }
    CRelay& iRelay;
    RSocket* iSock;
    TSockXfrLength iLen;
};

// --------------------------------------------------------- serial writer AO
// Asynchronous so the DTR watcher still runs during a write and can cancel
// it. The data is the socket reader's buffer, which is not re-armed until the
// write completes (flow control).
class CSerialWriter : public CActive
{
public:
    CSerialWriter(CRelay& aRelay) : CActive(EPriorityStandard), iRelay(aRelay)
        { CActiveScheduler::Add(this); }
    ~CSerialWriter() { Cancel(); }
    void Start(RComm* aPort, const TDesC8& aData)
        { iPort = aPort; iLen = aData.Length();
          iPort->Write(iStatus, TTimeIntervalMicroSeconds32(KSerialWriteTimeoutUs), aData);
          SetActive(); }
    TInt iLen;
private:
    void RunL();
    void DoCancel() { if (iPort) iPort->WriteCancel(); }
    CRelay& iRelay;
    RComm* iPort;
};

// ------------------------------------------------- DTR/RTS watcher AO
// The PC drops DTR and RTS when it closes the tty (Linux HUPCL). That ends
// the PC session, so the TCP session to the server is closed too and the next
// client starts from a clean server state (no half-sent stream frames).
class CSignalWatcher : public CActive
{
public:
    CSignalWatcher(CRelay& aRelay) : CActive(EPriorityStandard), iRelay(aRelay)
        { CActiveScheduler::Add(this); }
    ~CSignalWatcher() { Cancel(); }
    void Start(RComm* aPort) { iPort = aPort; iPort->NotifySignalChange(iStatus, iSignals, KSignalDTR | KSignalRTS); SetActive(); }
    TUint iSignals;
private:
    void RunL();
    void DoCancel() { if (iPort) iPort->NotifySignalChangeCancel(); }
    CRelay& iRelay;
    RComm* iPort;
};

// --------------------------------------------------------------- the relay
class CRelay : public CTimer
{
public:
    static CRelay* NewL();
    ~CRelay();
    void Begin() { After(1); }
    void OnSerial(TInt aErr, const TDesC8& aData);
    void OnSocket(TInt aErr, const TDesC8& aData);
    void OnSignals(TInt aErr, TUint aSignals);
    void OnSerialWritten(TInt aErr, TInt aLen);
private:
    CRelay() : CTimer(EPriorityLow) {}
    void ConstructL();
    void RunL();                  // timer: (re)open the port / re-check held bytes
    TBool OpenSerial();
    void CloseSerial();
    TBool OpenSocket();
    void CloseSocket();
    void SendRelayHello();
    TBool PcPresent();
    void Forward(const TDesC8& aData);
    void FlushHeld();
    void DropHeld(const TDesC8& aWhy);
    void ResetPort(const TDesC8& aWhy);

    RCommServ iCommServ;
    RComm iPort;
    TBool iPortOpen;
    RSocketServ iSs;
    RConnection iConn;
    TBool iConnOpen;
    RSocket iSock;
    TBool iSockOpen;
    CSerialReader* iSerialReader;
    CSockReader* iSockReader;
    CSignalWatcher* iSignalWatcher;
    CSerialWriter* iSerialWriter;
    TBuf8<KBufLen * 2> iHeld;     // serial bytes read while DTR/RTS were low
    TInt iHeldChecks;
    TInt iDropped;
    TUint iLastSignals;
    TInt iRetries;
    TInt iSerialBytes;
    TInt iSockBytes;
};

CRelay* CRelay::NewL()
{
    CRelay* self = new (ELeave) CRelay;
    CleanupStack::PushL(self);
    self->ConstructL();
    CleanupStack::Pop(self);
    return self;
}

void CRelay::ConstructL()
{
    CTimer::ConstructL();
    CActiveScheduler::Add(this);
    iSerialReader = new (ELeave) CSerialReader(*this);
    iSockReader = new (ELeave) CSockReader(*this);
    iSignalWatcher = new (ELeave) CSignalWatcher(*this);
    iSerialWriter = new (ELeave) CSerialWriter(*this);

    TInt err = StartC32();
    if (err != KErrNone && err != KErrAlreadyExists)
        Log(_L8("StartC32 err=%d"), err);
    err = iCommServ.Connect();
    Log(_L8("RCommServ::Connect err=%d"), err);
    User::LeaveIfError(err);
    err = iCommServ.LoadCommModule(KCsy);
    Log(_L8("LoadCommModule(ECACM) err=%d"), err);
    if (err != KErrNone && err != KErrAlreadyExists)
        User::Leave(err);
    TInt nports = 0;
    iCommServ.NumPorts(nports);
    TSerialInfo info;
    TBuf<32> modName;
    for (TInt i = 0; i < nports; i++) {
        if (iCommServ.GetPortInfo(i, modName, info) == KErrNone) {
            TBuf8<64> n8;
            n8.Copy(info.iName.Left(32));
            TBuf8<32> m8;
            m8.Copy(modName.Left(32));
            Log(_L8("csy %S name %S units %d-%d"), &m8, &n8, info.iLowUnit, info.iHighUnit);
        }
    }
    err = iSs.Connect();
    Log(_L8("RSocketServ::Connect err=%d"), err);
    User::LeaveIfError(err);
}

CRelay::~CRelay()
{
    Cancel();
    delete iSerialWriter;
    iSerialWriter = NULL;
    delete iSerialReader;
    delete iSockReader;
    delete iSignalWatcher;
    CloseSocket();
    CloseSerial();
    iSs.Close();
    iCommServ.Close();
}

void CRelay::RunL()
{
    if (iPortOpen) {
        // held-bytes check: forward them if the PC has the port open now,
        // drop them once it stays closed
        if (iHeld.Length() == 0)
            return;
        if (PcPresent()) {
            FlushHeld();
        } else if (++iHeldChecks >= KHoldChecks) {
            DropHeld(_L8("DTR/RTS low"));
        } else {
            After(KHoldCheckUs);
        }
        return;
    }
    if (!OpenSerial()) {
        After(KRetryUs);
        return;
    }
    iSerialReader->Start(&iPort);
    iLastSignals = iPort.Signals() & (KSignalDTR | KSignalRTS);
    Log(_L8("signals at open 0x%x"), iLastSignals);
    iSignalWatcher->Start(&iPort);
}

void CRelay::OnSignals(TInt aErr, TUint aSignals)
{
    if (aErr != KErrNone) {
        // ECACM may not support it: the relay still works, the TCP session
        // then just outlives the PC session until the server drops it.
        Log(_L8("NotifySignalChange err=%d (not watched)"), aErr);
        return;
    }
    TUint now = aSignals & KPcSignals;
    Log(_L8("signals 0x%x -> 0x%x"), iLastSignals, now);
    // DTR/RTS low means the PC closed the tty, even when the previous rise
    // was never reported (seen on the N79: "0x0 -> 0x0"). The session ends
    // here: TCP closed (cancels a pending serial write), and whatever is
    // still buffered either way belongs to it, unless the PC has already
    // opened the port again (then the new session's bytes may be queued).
    if (now == 0) {
        if (iSockOpen) {
            Log(_L8("PC closed the port, closing tcp"));
            CloseSocket();
        }
        if (iPortOpen && !PcPresent()) {
            // Reopen the port instead of only clearing its buffers: on an
            // N82 the same handle stopped reporting DTR after the first PC
            // session (0.6.2-0.6.6), so every later session got no answer.
            Log(_L8("PC closed the port, reopening it"));
            CloseSocket();
            CloseSerial();
            Cancel();
            After(500000);
            iLastSignals = 0;
            return;
        }
    } else if (iHeld.Length() > 0) {
        FlushHeld();
    }
    iLastSignals = now;
    if (iPortOpen)
        iSignalWatcher->Start(&iPort);
}

TBool CRelay::OpenSerial()
{
    // Two passes. Pass 1: exclusive open of ACM::0..3; the first port we own
    // is the free one (N79: ACM::0 is the modem and refuses, ACM::1 opens).
    // Pass 2 (nothing free): shared open, but never ACM::0 - on the N82 the
    // modem port accepts a shared open, and taking it breaks the link.
    // ACM::1 first: on the N79 and N82 in PC Suite mode it is the free port
    // the PC sees as the second ttyACM. ACM::0 (the modem) is tried last: it
    // can be briefly free while the phone's modem service starts.
    static const TInt units[] = { 1, 2, 3, 0 };
    TBool quiet = (iRetries > 0 && (iRetries % 30) != 0);   // log ~once a minute while retrying
    iRetries++;
    TInt unit = -1;
    for (TInt pass = 0; pass < 2 && unit < 0; pass++) {
        for (TUint i = 0; i < sizeof(units) / sizeof(units[0]); i++) {
            if (pass == 1 && units[i] == 0)
                continue;
            TBuf<16> name;
            name.Format(_L("ACM::%d"), units[i]);
            TInt err = iPort.Open(iCommServ, name,
                                  pass == 0 ? ECommExclusive : ECommShared, ECommRoleDCE);
            if (!quiet || err == KErrNone)
                Log(_L8("open ACM::%d pass %d (0=exclusive 1=shared) err=%d"),
                    units[i], pass, err);
            if (err == KErrNone) {
                unit = units[i];
                break;
            }
        }
    }
    if (unit < 0)
        return EFalse;
    {
        TCommConfig cfg;
        iPort.Config(cfg);
        cfg().iRate = EBps115200;
        cfg().iDataBits = EData8;
        cfg().iStopBits = EStop1;
        cfg().iParity = EParityNone;
        cfg().iHandshake = 0;
        cfg().iTerminatorCount = 0;
        TInt cerr = iPort.SetConfig(cfg);
        TInt berr = iPort.SetReceiveBufferLength(16384);
        Log(_L8("using ACM::%d (config err=%d rxbuf err=%d)"), unit, cerr, berr);
        iPortOpen = ETrue;
        // bytes the PC wrote while nobody had the port are not for us
        ResetPort(_L8("port opened"));
        iRetries = 0;
        return ETrue;
    }
}

void CRelay::CloseSerial()
{
    if (iSerialWriter)
        iSerialWriter->Cancel();
    iHeld.Zero();
    if (iSerialReader)
        iSerialReader->Cancel();
    if (iSignalWatcher)
        iSignalWatcher->Cancel();
    if (iPortOpen) {
        iPort.Close();
        iPortOpen = EFalse;
    }
}

TBool CRelay::OpenSocket()
{
    const TInt port = ServerPort();
    TInetAddr addr(INET_ADDR(127, 0, 0, 1), port);
    TRequestStatus st;

    // 1) plain socket, no RConnection (loopback should not need an IAP)
    TInt err = iSock.Open(iSs, KAfInet, KSockStream, KProtocolInetTcp);
    if (err == KErrNone) {
        iSock.Connect(addr, st);
        User::WaitForRequest(st);
        Log(_L8("tcp connect 127.0.0.1:%d plain err=%d"), port, st.Int());
        if (st.Int() == KErrNone) {
            iSockOpen = ETrue;
            return ETrue;
        }
        iSock.Close();
    } else {
        Log(_L8("RSocket::Open plain err=%d"), err);
    }

    // 2) attach to an already active connection (the server's Wi-Fi IAP)
    err = iConn.Open(iSs);
    if (err != KErrNone) {
        Log(_L8("RConnection::Open err=%d"), err);
        return EFalse;
    }
    iConnOpen = ETrue;
    TUint count = 0;
    err = iConn.EnumerateConnections(count);
    Log(_L8("EnumerateConnections err=%d count=%d"), err, count);
    if (err == KErrNone && count > 0) {
        TPckgBuf<TConnectionInfo> ci;
        err = iConn.GetConnectionInfo(1, ci);
        if (err == KErrNone)
            err = iConn.Attach(ci, RConnection::EAttachTypeNormal);
        Log(_L8("attach iap %d err=%d"), ci().iIapId, err);
    } else {
        // 3) start the default connection (may show the access point list)
        err = iConn.Start();
        Log(_L8("RConnection::Start err=%d"), err);
    }
    if (err == KErrNone) {
        err = iSock.Open(iSs, KAfInet, KSockStream, KProtocolInetTcp, iConn);
        if (err == KErrNone) {
            iSock.Connect(addr, st);
            User::WaitForRequest(st);
            Log(_L8("tcp connect via RConnection err=%d"), st.Int());
            if (st.Int() == KErrNone) {
                iSockOpen = ETrue;
                return ETrue;
            }
            iSock.Close();
        } else {
            Log(_L8("RSocket::Open(conn) err=%d"), err);
        }
    }
    iConn.Close();
    iConnOpen = EFalse;
    return EFalse;
}

void CRelay::CloseSocket()
{
    // a pending serial write uses the socket reader's buffer: stop it first
    if (iSerialWriter)
        iSerialWriter->Cancel();
    if (iSockReader)
        iSockReader->Cancel();
    if (iSockOpen) {
        iSock.Close();
        iSockOpen = EFalse;
        Log(_L8("tcp closed (in %d out %d)"), iSerialBytes, iSockBytes);
    }
    if (iConnOpen) {
        iConn.Close();
        iConnOpen = EFalse;
    }
    iSerialBytes = 0;
    iSockBytes = 0;
}

// First frame of the TCP session, before any byte from the PC: proves to
// the server that this session is the cable (see the header comment).
void CRelay::SendRelayHello()
{
    if (gToken.Length() == 0 || !iSockOpen)
        return;
    TBuf8<128> json;
    json.Copy(_L8("{\"op\":\"link.relay\",\"args\":{\"token\":\""));
    json.Append(gToken);
    json.Append(_L8("\"}}"));
    TBuf8<160> frame;
    frame.Append('S');
    frame.Append('L');
    frame.Append((TUint8)1);    // SL/1
    frame.Append((TUint8)0);    // REQ
    PutU32(frame, 0);           // seq 0
    PutU32(frame, (TUint32)json.Length());
    PutU32(frame, Crc32(json));
    frame.Append(json);
    TRequestStatus st;
    iSock.Write(frame, st);
    User::WaitForRequest(st);
    Log(_L8("relay token sent err=%d"), st.Int());
    if (st.Int() != KErrNone)
        CloseSocket();
}

TBool CRelay::PcPresent()
{
    return iPortOpen && (iPort.Signals() & KPcSignals) != 0;
}

// Discard everything buffered in the serial port, both directions.
void CRelay::ResetPort(const TDesC8& aWhy)
{
    if (!iPortOpen)
        return;
    TInt queued = iPort.QueryReceiveBuffer();
    iPort.ResetBuffers(KCommResetRx | KCommResetTx);
    if (queued > 0)
        Log(_L8("%S: dropped %d queued serial bytes"), &aWhy, queued);
}

void CRelay::DropHeld(const TDesC8& aWhy)
{
    if (iHeld.Length() > 0) {
        iDropped += iHeld.Length();
        Log(_L8("dropped %d stale serial bytes (%S; %d so far)"),
            iHeld.Length(), &aWhy, iDropped);
    }
    iHeld.Zero();
    iHeldChecks = 0;
}

void CRelay::FlushHeld()
{
    if (iHeld.Length() == 0)
        return;
    Log(_L8("PC present, forwarding %d held bytes"), iHeld.Length());
    Cancel();
    Forward(iHeld);
    iHeld.Zero();
    iHeldChecks = 0;
}

void CRelay::Forward(const TDesC8& aData)
{
    if (!iSockOpen) {
        Log(_L8("serial data (%d bytes), connecting to server"), aData.Length());
        if (OpenSocket()) {
            SendRelayHello();
            if (iSockOpen)
                iSockReader->Start(&iSock);
        } else {
            Log(_L8("server not reachable, dropped %d bytes"), aData.Length());
        }
    }
    if (iSockOpen) {
        TRequestStatus st;
        iSock.Write(aData, st);
        User::WaitForRequest(st);
        if (st.Int() != KErrNone) {
            Log(_L8("tcp write err=%d"), st.Int());
            CloseSocket();
        } else {
            iSerialBytes += aData.Length();
        }
    }
}

void CRelay::OnSerial(TInt aErr, const TDesC8& aData)
{
    if (aErr != KErrNone) {
        Log(_L8("serial read err=%d, closing port, retry in 2s"), aErr);
        CloseSocket();       // the PC session is gone too
        CloseSerial();
        Cancel();
        After(KRetryUs);
        return;
    }
    if (aData.Length() > 0) {
        if (PcPresent()) {
            if (iHeld.Length() > 0)
                FlushHeld();
            Forward(aData);
        } else {
            // DTR/RTS low: stale bytes, or a signal change not seen yet.
            // Never connect to the server for them; hold them briefly.
            if (iSockOpen) {
                Log(_L8("serial data with DTR/RTS low, closing tcp"));
                CloseSocket();
            }
            if (iHeld.Length() + aData.Length() > iHeld.MaxLength())
                DropHeld(_L8("hold buffer full"));
            if (iHeld.Length() == 0) {
                iHeldChecks = 0;
                Cancel();
                After(KHoldCheckUs);
            }
            iHeld.Append(aData);      // aData <= KBufLen < MaxLength
        }
    }
    iSerialReader->Start(&iPort);
}

void CRelay::OnSocket(TInt aErr, const TDesC8& aData)
{
    if (aErr != KErrNone) {
        Log(_L8("tcp read err=%d"), aErr);
        CloseSocket();       // reconnect on the next serial bytes
        return;
    }
    if (!iPortOpen) {
        CloseSocket();
        return;
    }
    if (aData.Length() > 0) {
        if (!PcPresent()) {
            // nobody reads the port: writing would only queue the reply for
            // the next PC session (and block)
            Log(_L8("PC gone (DTR/RTS low): dropping %d reply bytes, closing tcp"),
                aData.Length());
            CloseSocket();
            ResetPort(_L8("PC gone"));
            return;
        }
        iSerialWriter->Start(&iPort, aData);   // re-arms the reader when done
        return;
    }
    iSockReader->Start(&iSock);
}

void CRelay::OnSerialWritten(TInt aErr, TInt aLen)
{
    if (aErr != KErrNone) {
        // timeout (-33) or cable trouble: the PC is not reading. End the
        // session and drop what is queued so the next session starts clean.
        Log(_L8("serial write err=%d, closing tcp"), aErr);
        CloseSocket();
        ResetPort(_L8("serial write failed"));
        return;
    }
    iSockBytes += aLen;
    if (iSockOpen)
        iSockReader->Start(&iSock);
}

void CSerialReader::RunL() { iRelay.OnSerial(iStatus.Int(), iBuf); }
void CSockReader::RunL() { iRelay.OnSocket(iStatus.Int(), iBuf); }
void CSignalWatcher::RunL() { iRelay.OnSignals(iStatus.Int(), iSignals); }
void CSerialWriter::RunL() { iRelay.OnSerialWritten(iStatus.Int(), iLen); }

// -------------------------------------------------------------------- main
// Watchdog: the relay only makes sense while a server runs: the SymbioLink app
// (SID 0xE7A3D601) or symbiolinkd (0xE7A3D5FB, serves the same port while
// the app is closed). When both are gone for two checks in a row, stop, so an
// upgrade can replace this exe without "Unable to delete file". Before 0.6.2
// only the app counted, so the cable died whenever the app was closed.
const TUint32 KAppSid = 0xE7A3D601;
const TUint32 KDaemonSid = 0xE7A3D5FB;
static TInt gAppMisses = 0;

static TBool AppRunning()
{
    TFindProcess finder(_L("*"));
    TFullName name;
    while (finder.Next(name) == KErrNone) {
        RProcess p;
        if (p.Open(finder) != KErrNone)
            continue;
        TUint32 sid = p.SecureId().iId;
        TBool hit = ((sid == KAppSid || sid == KDaemonSid) && p.ExitType() == EExitPending);
        p.Close();
        if (hit)
            return ETrue;
    }
    return EFalse;
}

static TInt WatchApp(TAny*)
{
    if (AppRunning()) {
        gAppMisses = 0;
        return 1;
    }
    if (++gAppMisses >= 2) {
        Log(_L8("neither the SymbioLink app nor symbiolinkd runs, relay exits"));
        CActiveScheduler::Stop();
        return 0;
    }
    return 1;
}

static void MainL()
{
    RMutex mutex;
    TInt err = mutex.CreateGlobal(KMutexName);
    if (err == KErrAlreadyExists) {
        Log(_L8("already running, exit"));
        return;
    }
    User::LeaveIfError(err);
    CleanupClosePushL(mutex);

    ReadToken();
    Log(_L8("%S starting (session token: %d hex digits)"), &KVersion, gToken.Length());
    CActiveScheduler* sched = new (ELeave) CActiveScheduler;
    CleanupStack::PushL(sched);
    CActiveScheduler::Install(sched);

    CRelay* relay = CRelay::NewL();
    CleanupStack::PushL(relay);
    relay->Begin();
    CPeriodic* watch = CPeriodic::NewL(CActive::EPriorityIdle);
    CleanupStack::PushL(watch);
    watch->Start(5000000, 5000000, TCallBack(WatchApp, NULL));
    CActiveScheduler::Start();

    CleanupStack::PopAndDestroy(watch);
    CleanupStack::PopAndDestroy(relay);
    CleanupStack::PopAndDestroy(sched);
    CleanupStack::PopAndDestroy(&mutex);
}

GLDEF_C TInt E32Main()
{
    __UHEAP_MARK;
    CTrapCleanup* cleanup = CTrapCleanup::New();
    RFs fs;
    if (fs.Connect() == KErrNone)
        gFs = &fs;
    TRAPD(err, MainL());
    if (err != KErrNone)
        Log(_L8("symbiolink_usb fatal leave %d"), err);
    gFs = NULL;
    fs.Close();
    delete cleanup;
    __UHEAP_MARKEND;
    return err;
}
