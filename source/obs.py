"""Small client for the WebSocket server built into OBS 28 and later."""
import base64
import hashlib
import json
import threading
import time
import uuid

_lock = threading.Lock()
_ws = None
_conf = None
_retry_after = 0.0


def auth_string(password, salt, challenge):
    def b64sha(s):
        return base64.b64encode(hashlib.sha256(s.encode()).digest()).decode()
    return b64sha(b64sha(password + salt) + challenge)


def _connect(conf):
    import websocket
    host, port, password = conf
    ws = websocket.create_connection("ws://%s:%d" % (host, port), timeout=3)
    try:
        hello = json.loads(ws.recv())["d"]
        ident = {"rpcVersion": 1, "eventSubscriptions": 0}
        a = hello.get("authentication")
        if a:
            ident["authentication"] = auth_string(password, a["salt"], a["challenge"])
        ws.send(json.dumps({"op": 1, "d": ident}))
        if json.loads(ws.recv()).get("op") != 2:
            raise RuntimeError("OBS refused the password")
    except Exception:
        ws.close()
        raise
    return ws


def request(settings, kind, data=None):
    global _ws, _conf, _retry_after
    s = settings or {}
    conf = (str(s.get("host") or "127.0.0.1"), int(s.get("port") or 4455), str(s.get("password") or ""))
    with _lock:
        if _ws is not None and conf != _conf:
            _ws.close()
            _ws = None
        if conf != _conf:
            _retry_after = 0.0
        _conf = conf
        if _ws is None:
            if time.time() < _retry_after:
                raise RuntimeError("OBS not reachable")
            try:
                _ws = _connect(conf)
            except Exception:
                _retry_after = time.time() + 3
                raise
        rid = uuid.uuid4().hex
        try:
            _ws.send(json.dumps({"op": 6, "d": {"requestType": kind, "requestId": rid,
                                                 "requestData": data or {}}}))
            while True:
                m = json.loads(_ws.recv())
                if m.get("op") == 7 and m["d"].get("requestId") == rid:
                    break
        except Exception:
            try:
                _ws.close()
            finally:
                _ws = None
            raise
    st = m["d"].get("requestStatus", {})
    if not st.get("result"):
        raise RuntimeError("OBS: %s" % (st.get("comment") or st.get("code")))
    return m["d"].get("responseData") or {}


ACTIONS = {"record": "ToggleRecord", "pause": "ToggleRecordPause", "stream": "ToggleStream",
           "vcam": "ToggleVirtualCam", "replay": "SaveReplayBuffer",
           "mute": "ToggleInputMute", "scene": "SetCurrentProgramScene"}


def do_action(settings, what, name=""):
    data = {}
    if what == "mute":
        data = {"inputName": name}
    elif what == "scene":
        data = {"sceneName": name}
    request(settings, ACTIONS[what], data)


def state(settings, what, name=""):
    """(text, active) for a live key."""
    if what == "scene":
        d = request(settings, "GetCurrentProgramScene")
        cur = d.get("sceneName") or d.get("currentProgramSceneName") or ""
        if name:
            return ("LIVE" if cur == name else "off"), cur == name
        return cur, False
    if what == "mute":
        on = bool(request(settings, "GetInputMute", {"inputName": name}).get("inputMuted"))
        return ("MUTED" if on else "on"), on
    kind = {"record": "GetRecordStatus", "pause": "GetRecordStatus", "stream": "GetStreamStatus",
            "vcam": "GetVirtualCamStatus", "replay": "GetReplayBufferStatus"}[what]
    d = request(settings, kind)
    on = bool(d.get("outputPaused" if what == "pause" else "outputActive"))
    return ("ON" if on else "off"), on
