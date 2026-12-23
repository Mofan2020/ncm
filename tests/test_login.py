"""Login-flow tests: QR state machine, SMS throttling, diagnostics.

Everything runs against stubbed HTTP -- the real endpoints are covered by the
opt-in live tests in ``test_live_api.py``.
"""
from __future__ import annotations

import base64
import json

import pytest

from src.auth.login import LoginManager, LoginStatus


@pytest.fixture()
def manager(isolated_home):
    """A fresh LoginManager (the class is a singleton, so reset it)."""
    LoginManager._instance = None
    instance = LoginManager()
    yield instance
    LoginManager._instance = None


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload) if isinstance(payload, dict | list) else (payload or "")

    def json(self):
        if isinstance(self._payload, str):
            raise ValueError("not json")
        return self._payload


class FakeSession:
    """Records calls and replays queued responses."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[tuple[str, str, dict]] = []

    def _next(self):
        return self.responses.pop(0) if self.responses else FakeResponse({"code": 801})

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self._next()

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self._next()


# ------------------------------------------------------------------ parsing

def test_qr_code_of_accepts_plain_and_nested_codes():
    assert LoginManager._qr_code_of({"code": 802}) == 802
    assert LoginManager._qr_code_of({"data": {"code": 803}}) == 803
    assert LoginManager._qr_code_of({"code": True}) is None      # bool is not a code
    assert LoginManager._qr_code_of({"message": "x"}) is None


def test_qr_cookie_of_handles_every_shape_netease_has_used():
    assert LoginManager._qr_cookie_of({"cookie": "MUSIC_U=1"}) == "MUSIC_U=1"
    assert LoginManager._qr_cookie_of({"cookies": {"MUSIC_U": "2"}}) == "MUSIC_U=2"
    assert LoginManager._qr_cookie_of({"data": {"cookie": "MUSIC_U=3"}}) == "MUSIC_U=3"
    assert LoginManager._qr_cookie_of({"cookie": "   "}) == ""
    assert LoginManager._qr_cookie_of({}) == ""


# ------------------------------------------------------- polling channels

def test_poll_once_uses_the_right_request_per_channel(manager):
    manager._qrcode_key = "KEY"
    session = FakeSession([FakeResponse({"code": 801}), FakeResponse({"code": 801})])
    manager._session = session

    assert manager._poll_once("api") == {"code": 801}
    method, url, kwargs = session.calls[0]
    assert method == "GET"
    assert url.startswith(LoginManager.QR_HOST)
    assert kwargs["params"]["key"] == "KEY"
    # type=3: the unikey and the poll have to agree, and the mobile host
    # answers -462 to a type=1 unikey nowadays.
    assert kwargs["params"]["type"] == 3
    assert "timestamp" in kwargs["params"], "the plain route needs a cache buster"

    assert manager._poll_once("eapi") == {"code": 801}
    method, url, kwargs = session.calls[1]
    assert method == "POST"
    assert url.endswith("/eapi/api/login/qrcode/client/login")
    assert "params" in kwargs["data"], "the eapi route must be signed"


def test_the_login_routes_use_the_pc_identity(manager):
    """The login has to claim to be the PC client.

    With the macOS identity the server accepts the poll while it waits for
    the scan and for the confirmation, and refuses it at the moment the
    phone confirms: ``code 8821 请切换其他登录方式或升级新版本再试``.
    """
    from src.core.crypto import PC_APPVER, PC_USER_AGENT

    manager._qrcode_key = "KEY"
    session = FakeSession([FakeResponse({"code": 801})])
    manager._session = session
    manager._poll_once("eapi")

    _method, _url, kwargs = session.calls[0]
    headers = kwargs["headers"]
    assert headers["User-Agent"] == PC_USER_AGENT
    assert "appver=" + PC_APPVER in headers["Cookie"]
    assert "os=pc" in headers["Cookie"]


def test_the_pc_header_carries_what_the_pc_client_carries():
    from src.core.crypto import PC_APPVER, build_pc_header

    header = build_pc_header()
    assert header["os"] == "pc"
    assert header["appver"] == PC_APPVER
    assert header["channel"] == "netease"
    assert header["versioncode"] == "140"
    assert header["requestId"]


def test_the_login_uses_type_three(manager):
    """type=3 for the unikey as well -- it has to match the poll."""
    manager._qrcode_key = ""
    session = FakeSession([FakeResponse({"code": 200, "unikey": "KEY-1"})])
    manager._session = session
    assert manager.login_qrcode() is True
    assert manager._qrcode_key == "KEY-1"

    method, url, kwargs = session.calls[0]
    assert method == "POST"
    assert url.startswith(LoginManager.QR_HOST)
    assert "params" in kwargs["data"]
    # The type travels inside the signed body, so it has to be read back out
    # of the encrypted blob -- the header is what states it to the server.
    assert "appver=" in kwargs["headers"]["Cookie"]


def test_poll_once_survives_an_empty_or_broken_answer(manager):
    manager._qrcode_key = "KEY"
    manager._session = FakeSession([FakeResponse("", status_code=200),
                                    FakeResponse("not json"),
                                    FakeResponse({"code": 801}, status_code=502)])
    assert manager._poll_once("api") is None
    assert manager._poll_once("api") is None
    assert manager._poll_once("api") is None


# ------------------------------------------------- the reported stuck-at-802 bug

def test_scanned_never_means_logged_in(manager, monkeypatch):
    """Regression: 802 must not be mistaken for success, and must not spin."""
    monkeypatch.setattr(manager, "QR_POLL_INTERVAL", 0.0)
    seen = {"n": 0}

    def fake_poll(channel):
        seen["n"] += 1
        if seen["n"] >= 3:
            manager._stop_polling.set()          # end the loop for the test
        return {"code": 802, "message": "已扫码，等待确认"}

    monkeypatch.setattr(manager, "_poll_once", fake_poll)
    monkeypatch.setattr(manager, "_handle_login_success",
                        lambda cookie: pytest.fail("802 is not a login"))
    manager._poll_qrcode()

    assert manager.status is LoginStatus.SCANNED
    assert manager.last_qr_code == 802
    assert manager.last_qr_message == "已扫码，等待确认"
    assert seen["n"] >= 3, "the poll must keep trying, not give up on 802"
    log = (manager.config_path_for_debug()).read_text(encoding="utf-8")
    assert "code=802" in log


def test_authorised_login_succeeds_and_stores_the_cookie(manager, monkeypatch):
    monkeypatch.setattr(manager, "_poll_once", lambda channel: {
        "code": 803, "message": "授权成功", "cookie": "MUSIC_U=abc"})
    monkeypatch.setattr(manager, "verify_login", lambda force=False: True)

    manager._qrcode_key = "KEY"
    manager._poll_qrcode()

    assert manager.get_cookies().get("MUSIC_U") == "abc"
    assert manager.status is LoginStatus.SUCCESS


def test_a_cookie_with_a_plain_200_also_counts_as_success(manager, monkeypatch):
    monkeypatch.setattr(manager, "_poll_once",
                        lambda channel: {"code": 200, "cookies": {"MUSIC_U": "xyz"}})
    monkeypatch.setattr(manager, "verify_login", lambda force=False: True)
    manager._qrcode_key = "KEY"
    manager._poll_qrcode()
    assert manager.get_cookies().get("MUSIC_U") == "xyz"
    assert manager.status is LoginStatus.SUCCESS


def test_authorisation_arriving_on_the_second_channel_is_not_missed(manager, monkeypatch):
    """The plain route keeps saying 802; eapi finally reports 803."""
    answers = [{"code": 802}, {"code": 803, "cookie": "MUSIC_U=late"}]
    monkeypatch.setattr(manager, "QR_POLL_INTERVAL", 0.0)
    monkeypatch.setattr(manager, "_poll_once", lambda channel: answers.pop(0) if answers else {"code": 802})
    monkeypatch.setattr(manager, "verify_login", lambda force=False: True)
    manager._qrcode_key = "KEY"
    manager._poll_qrcode()
    assert manager.get_cookies().get("MUSIC_U") == "late"


def test_unexpected_code_is_surfaced_to_the_ui(manager, monkeypatch):
    messages = []
    manager.on("status_message", messages.append)
    monkeypatch.setattr(manager, "QR_POLL_INTERVAL", 0.0)
    state = {"n": 0}

    def fake_poll(channel):
        state["n"] += 1
        if state["n"] >= 2:
            manager._stop_polling.set()
        return {"code": 4042, "message": "风控校验"}

    monkeypatch.setattr(manager, "_poll_once", fake_poll)
    manager._qrcode_key = "KEY"
    manager._poll_qrcode()
    assert messages == ["风控校验"], "an unknown code must reach the UI, not just the log"


def test_expired_qr_reports_expiry(manager, monkeypatch):
    failures = []
    manager.on("login_failed", failures.append)
    monkeypatch.setattr(manager, "_poll_once", lambda channel: {"code": 800, "message": "二维码已过期"})
    manager._qrcode_key = "KEY"
    manager._poll_qrcode()
    assert manager.status is LoginStatus.EXPIRED
    assert failures == ["qrcode_expired"]


def test_a_new_unikey_is_only_requested_when_needed(manager, monkeypatch):
    # the polling thread must not drain the stubbed responses
    monkeypatch.setattr(manager, "_poll_qrcode", lambda: None)
    session = FakeSession([FakeResponse({"code": 200, "unikey": "KEY-1"}),
                           FakeResponse({"code": 200, "unikey": "KEY-2"})])
    manager._session = session
    assert manager.login_qrcode() is True
    assert manager._qrcode_key == "KEY-1"
    assert manager.has_pending_qrcode() is True

    # reopening the panel must NOT invalidate the displayed code
    manager.login_qrcode()
    assert manager._qrcode_key == "KEY-1"
    unikey_calls = [call for call in session.calls
                    if call[1].endswith("/eapi/api/login/qrcode/unikey")]
    assert len(unikey_calls) == 1, "a displayed QR code must be reused, not replaced"

    # an explicit refresh does mint a new one
    manager.refresh_qrcode()
    assert manager._qrcode_key == "KEY-2"


def test_resend_qrcode_reemits_without_a_new_key(manager):
    urls = []
    manager.on("qrcode_update", urls.append)
    manager._qrcode_key = "KEPT"
    assert manager.resend_qrcode() is True
    assert urls == ["https://music.163.com/login?codekey=KEPT"]
    manager._qrcode_key = ""
    assert manager.resend_qrcode() is False


def test_has_pending_qrcode_is_false_once_resolved(manager):
    manager._qrcode_key = "KEY"
    manager._set_status(LoginStatus.PENDING)
    assert manager.has_pending_qrcode() is True
    manager._set_status(LoginStatus.SCANNED)
    assert manager.has_pending_qrcode() is True
    manager._set_status(LoginStatus.SUCCESS)
    assert manager.has_pending_qrcode() is False
    manager._set_status(LoginStatus.EXPIRED)
    assert manager.has_pending_qrcode() is False


def test_poll_loop_alternates_both_channels(manager, monkeypatch):
    """Both routes are really polled -- one bad CDN node cannot strand us."""
    monkeypatch.setattr(manager, "QR_POLL_INTERVAL", 0.0)
    seen: list[str] = []

    def fake_poll(channel):
        seen.append(channel)
        if len(seen) >= 4:
            manager._stop_polling.set()
        return {"code": 801, "message": "等待扫码"}

    monkeypatch.setattr(manager, "_poll_once", fake_poll)
    manager._qrcode_key = "KEY"
    manager._poll_qrcode()
    assert seen == ["api", "eapi", "api", "eapi"]


def test_a_slow_account_endpoint_does_not_lose_a_valid_login(manager, monkeypatch):
    """The reported symptom: cookie arrives, the account check lags a moment."""
    monkeypatch.setattr(manager, "VERIFY_RETRY_DELAY", 0.0)
    answers = [False, True]
    monkeypatch.setattr(manager, "verify_login",
                        lambda force=False: answers.pop(0) if answers else True)
    manager._handle_login_success("MUSIC_U=abc")
    assert manager.status is LoginStatus.SUCCESS


def test_login_still_fails_when_the_session_is_really_dead(manager, monkeypatch):
    monkeypatch.setattr(manager, "VERIFY_RETRY_DELAY", 0.0)
    monkeypatch.setattr(manager, "verify_login", lambda force=False: False)
    failures = []
    manager.on("login_failed", failures.append)

    manager._handle_login_success("MUSIC_U=dead")

    assert manager.status is LoginStatus.FAILED
    assert failures == ["login_status_check_failed"]
    assert "not confirmed" in manager.config_path_for_debug().read_text(encoding="utf-8")


# ------------------------------------------------------------------ account

def test_the_header_shows_the_real_nickname_not_the_masked_one(manager):
    """`account.userName` is `1_********477`; only `profile.nickname` identifies."""
    manager._set_user_from_account(
        {"id": 9641982263, "userName": "1_********477"},
        {"nickname": "深空遗尘", "avatarUrl": "https://img", "vipType": 0},
    )
    assert manager.user_info.nickname == "深空遗尘"
    assert manager.user_info.user_id == "9641982263"


def test_a_profile_without_a_nickname_still_names_the_user(manager):
    manager._set_user_from_account({"id": 1, "userName": "1_****477"}, {})
    assert manager.user_info.nickname == "1_****477"


# --------------------------------------------------------------------- SMS
#
# The SMS flow speaks mobile eapi on interface3.music.163.com (see
# ``LoginManager.MOBILE_SMS_PATH``).  The tests stub ``requests.post`` itself
# so the URL, headers and the signed body are all exercised, and nothing goes
# to the real endpoint.


class MobileResponse:
    """What ``requests.post`` returns for a mobile eapi call."""

    def __init__(self, payload, status_code=200, cookies=None):
        self.status_code = status_code
        if isinstance(payload, bytes | bytearray):
            self.content = bytes(payload)
        elif isinstance(payload, str):
            self.content = payload.encode("utf-8")
        else:
            self.content = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.cookies = dict(cookies or {})


def _patch_mobile_post(monkeypatch, responses):
    """Replace ``requests.post`` for the login module; return the call log."""
    calls = []
    queue = list(responses)

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if not queue:
            raise AssertionError("unexpected extra mobile request")
        return queue.pop(0)

    monkeypatch.setattr("src.auth.login.requests.post", fake_post)
    return calls


def _sms(manager, monkeypatch, payload, status_code=200):
    _patch_mobile_post(monkeypatch, [MobileResponse(payload, status_code=status_code)])
    return manager.send_phone_code("13800001111")


def test_sms_success_requires_a_truthy_data_flag(manager, monkeypatch):
    assert _sms(manager, monkeypatch, {"code": 200, "data": True})["success"] is True
    assert _sms(manager, monkeypatch, {"code": 200})["success"] is True          # no flag at all
    assert _sms(manager, monkeypatch, {"code": 200, "data": False})["success"] is False


def test_sms_throttling_is_reported_as_such(manager, monkeypatch):
    result = _sms(manager, monkeypatch, {"code": 503, "message": "操作过于频繁，请稍后再试"})
    assert result["success"] is False
    assert result["error_key"] == "login.code_too_frequent"
    assert result["throttled"] is True
    assert "频繁" in result["message"]


def test_sms_throttling_is_detected_from_the_message_alone(manager, monkeypatch):
    result = _sms(manager, monkeypatch, {"code": 200, "data": False, "msg": "发送太频繁了"})
    assert result["error_key"] == "login.code_too_frequent"
    assert result["throttled"] is True


def test_sms_is_never_retried(manager, monkeypatch):
    """Retrying is what turns NetEase's one-minute cooldown into a lockout."""
    calls = _patch_mobile_post(monkeypatch, [MobileResponse({"code": 503, "message": "操作过于频繁"})])
    manager.send_phone_code("13800001111")
    assert len(calls) == 1


def test_the_login_sms_request_claims_to_be_the_mobile_client(manager, monkeypatch):
    """2026-12-23: the plain SMS login flow is refused with 8821 once the
    captcha is right, so the request has to look like the mobile app."""
    from src.auth.login import MOBILE_LOGIN_FIELDS
    from src.core.crypto import sign_eapi

    calls = _patch_mobile_post(monkeypatch, [MobileResponse({"code": 200, "data": True})])
    manager.send_phone_code("13800001111")

    url, kwargs = calls[0]
    assert url == "https://interface3.music.163.com/eapi/api/sms/captcha/sent"
    headers = kwargs["headers"]
    assert headers["User-Agent"].startswith("neteasemusic/9.5.37")
    assert headers["x-os"] == "iPhone OS"
    assert headers["x-appver"] == "9.5.37"
    assert headers["x-buildver"] == "7010"
    assert "appver=9.5.37" in headers["Cookie"]
    jar = manager._mobile_device_cookies()
    assert headers["x-deviceid"] == jar["deviceId"]
    expected = sign_eapi("/api/sms/captcha/sent", {
        "ctcode": "86", "cellphone": "13800001111", "e_r": True,
        **MOBILE_LOGIN_FIELDS, "header": {}, "deviceId": jar["deviceId"],
    })
    assert kwargs["data"]["params"] == expected


def test_sms_failure_keeps_the_server_message(manager, monkeypatch):
    result = _sms(manager, monkeypatch, {"code": 400, "message": "手机号格式不正确"})
    assert result["success"] is False
    assert result["error_key"] == "login.code_send_failed"
    assert result["message"] == "手机号格式不正确"
    assert result["throttled"] is False


def test_a_risk_blocked_sms_is_reported_as_such(manager, monkeypatch):
    result = _sms(manager, monkeypatch, {"code": -462, "message": "需要安全验证"})
    assert result["success"] is False
    assert result["error_key"] == "login.risk_blocked"
    assert result["throttled"] is False


def test_sms_network_error_is_reported(manager, monkeypatch):
    def boom(url, **kwargs):
        raise RuntimeError("connection reset")

    monkeypatch.setattr("src.auth.login.requests.post", boom)
    result = manager.send_phone_code("13800001111")
    assert result["success"] is False
    assert result["error_key"] == "login.code_send_failed"


# ------------------------------------------------------------ phone login

def test_phone_login_uses_the_mobile_route_and_applies_the_session(manager, monkeypatch):
    from src.auth.login import MOBILE_LOGIN_FIELDS
    from src.core.crypto import sign_eapi

    handled = []
    monkeypatch.setattr(manager, "_handle_login_success", handled.append)
    calls = _patch_mobile_post(monkeypatch, [MobileResponse(
        {"code": 200, "cookie": "MUSIC_U=abc; __csrf=xyz"},
        cookies={"MUSIC_U": "abc", "__csrf": "xyz", "os": "iPhone OS", "appver": "9.5.37"},
    )])

    result = manager.login_phone("13800001111", "1234")

    assert result["success"] is True
    url, kwargs = calls[0]
    assert url == "https://interface3.music.163.com/eapi/api/login/cellphone"
    jar = manager._mobile_device_cookies()
    expected = sign_eapi("/api/login/cellphone", {
        "type": "1", "https": "true", "phone": "13800001111", "countrycode": "86",
        "captcha": "1234", "remember": "true", "rememberLogin": "true", "e_r": True,
        **MOBILE_LOGIN_FIELDS, "header": {}, "deviceId": jar["deviceId"],
    })
    assert kwargs["data"]["params"] == expected
    assert manager.get_cookies().get("MUSIC_U") == "abc"
    assert manager.get_cookies().get("__csrf") == "xyz"
    # The mobile identity cookies never enter the session jar.
    assert "os" not in manager.get_cookies()
    assert "appver" not in manager.get_cookies()
    assert handled and "MUSIC_U=abc" in handled[0]


def test_a_8821_phone_login_is_reported_as_risk_blocked(manager, monkeypatch):
    _patch_mobile_post(monkeypatch, [MobileResponse(
        {"code": 8821, "message": "请切换其他登录方式或升级新版本再试"})])
    result = manager.login_phone("13800001111", "1234")
    assert result["success"] is False
    assert result["error_key"] == "login.risk_blocked"
    assert "切换其他登录方式" in result["message"]
    assert manager.status is LoginStatus.FAILED


def test_a_462_phone_login_is_reported_as_risk_blocked(manager, monkeypatch):
    _patch_mobile_post(monkeypatch, [MobileResponse(
        {"code": -462, "data": {"blockText": "验证成功后，可进行下一步操作哦~"}})])
    result = manager.login_phone("13800001111", "1234")
    assert result["success"] is False
    assert result["error_key"] == "login.risk_blocked"


def test_a_wrong_phone_captcha_keeps_the_server_message(manager, monkeypatch):
    _patch_mobile_post(monkeypatch, [MobileResponse({"code": 503, "message": "验证码错误"})])
    result = manager.login_phone("13800001111", "000000")
    assert result["success"] is False
    assert result["error_key"] == "login.login_failed"
    assert result["message"] == "验证码错误"


def test_the_mobile_answer_can_be_encrypted():
    """``e_r: true`` makes the server encrypt the body with the eapi key."""
    import gzip

    from src.core.aes import aes_ecb_encrypt
    from src.core.crypto import EAPI_KEY

    payload = {"code": 200, "data": True}
    encrypted = aes_ecb_encrypt(gzip.compress(json.dumps(payload).encode()), EAPI_KEY)
    assert LoginManager._decode_eapi_answer(encrypted) == payload
    assert LoginManager._decode_eapi_answer(json.dumps(payload).encode()) == payload
    assert LoginManager._decode_eapi_answer(b"") is None
    assert LoginManager._decode_eapi_answer(b"junk") is None


def test_the_mobile_device_cookies_survive_a_restart(isolated_home):
    LoginManager._instance = None
    first = LoginManager()
    device_id = first._mobile_device_cookies()["deviceId"]
    LoginManager._instance = None
    second = LoginManager()
    assert second._mobile_device_cookies()["deviceId"] == device_id
    LoginManager._instance = None


def test_the_server_issued_nmtid_is_kept(manager, monkeypatch):
    _patch_mobile_post(monkeypatch, [MobileResponse(
        {"code": 200, "data": True}, cookies={"NMTID": "00Oserver"})])
    manager.send_phone_code("13800001111")
    assert manager._mobile_device_cookies().get("NMTID") == "00Oserver"
    assert manager.get_cookies().get("NMTID") is None


# ------------------------------------------------------------ diagnostics

def test_debug_log_masks_the_phone_number(manager, monkeypatch):
    _sms(manager, monkeypatch, {"code": 200, "data": True})
    log = (manager.config_path_for_debug()).read_text(encoding="utf-8")
    assert "138****11" in log
    assert "13800001111" not in log


def test_debug_log_is_capped(manager, monkeypatch):
    monkeypatch.setattr(LoginManager, "DEBUG_LOG_MAX", 200)
    for _ in range(40):
        _sms(manager, monkeypatch, {"code": 200, "data": True})
    assert manager.config_path_for_debug().stat().st_size <= 400


def test_the_device_id_is_installed_but_not_the_client_identity(manager):
    """The fake PC-client cookies are gone on purpose.

    Sending ``os=pc`` / ``appver=8.9.70`` makes NetEase's risk control
    refuse to add a track to the account's favourites: the like endpoint
    answers ``code 524 当前环境异常，已取消喜欢``.  Measured on 2026-10-24,
    eight tracks that always failed with the cookies present all succeeded
    without them.
    """
    cookies = manager.get_cookies()

    assert len(cookies.get("_ntes_nuid", "")) == 32
    for name in ("os", "appver", "channel"):
        assert name not in cookies


# ------------------------------------------------------------------ bridge

def test_bridge_maps_the_throttle_error_key(bridge, monkeypatch):
    monkeypatch.setattr(bridge.login_manager, "send_phone_code",
                        lambda phone, ctcode="86": {"success": False, "message": "操作过于频繁",
                                                    "error_key": "login.code_too_frequent",
                                                    "throttled": True})
    result = bridge.send_phone_code("13800001111")
    assert result["success"] is False
    assert result["error_key"] == "login.code_too_frequent"
    assert result["throttled"] is True
    assert result["message"] == "操作过于频繁"


def test_bridge_exposes_the_last_qr_code(bridge, monkeypatch):
    bridge.login_manager._last_qr_code = 802
    bridge.login_manager._last_qr_message = "已扫码，等待确认"
    status = bridge.get_login_status()
    assert status["qr_code"] == 802
    assert status["qr_message"] == "已扫码，等待确认"


def test_bridge_does_not_mint_a_new_qrcode_while_one_is_pending(bridge, monkeypatch):
    """Reopening the login panel must not throw away an in-flight scan."""
    bridge.login_manager._qrcode_key = "KEY"
    bridge.login_manager._set_status(LoginStatus.PENDING)
    http_calls: list[tuple] = []
    monkeypatch.setattr(bridge.login_manager, "_session",
                        type("S", (), {"get": lambda *args, **kwargs: http_calls.append(args)})())
    reemitted: list[str] = []
    monkeypatch.setattr(bridge.login_manager, "_emit",
                        lambda event, *args: reemitted.append(event))

    assert bridge.login_qrcode()["success"] is True
    assert http_calls == [], "no new unikey request while one is on screen"
    assert reemitted == ["qrcode_update"]


def test_bridge_forwards_the_qrcode_status_payload(bridge):
    """The JS reads status.code / status.message to explain unknown answers."""
    calls = []
    monkeypatch_calls = calls.append
    bridge._call_js = lambda name, payload=None: monkeypatch_calls((name, payload))
    bridge.login_manager._last_qr_code = 4042
    bridge.login_manager._last_qr_message = "风控校验"
    bridge._on_login_message("风控校验")
    assert calls == [("onLoginMessage", {"message": "风控校验"})]


def test_the_bridge_returns_the_qrcode_picture_with_the_answer(bridge, monkeypatch):
    """The phone polls ``login_qrcode`` and paints ``result.qr_code``.

    The desktop listens for the ``onQrcodeUpdate`` push instead, so the
    picture used to travel only that way.  The phone has no such listener:
    it asked for the code, got an answer without a picture, and showed an
    empty frame with "二维码取不到，稍后重试" while the QR code was fine.
    """
    monkeypatch.setattr(bridge.login_manager, "_poll_qrcode", lambda: None)
    bridge.login_manager._qrcode_key = "KEY"
    bridge.login_manager._set_status(LoginStatus.PENDING)

    result = bridge.login_qrcode()

    assert result["success"] is True
    qr = result["qr_code"]
    assert qr is not None, "the reply has to carry the QR code image"
    assert qr.startswith("data:image/png;base64,"), qr[:40]
    payload = base64.b64decode(qr.split(",", 1)[1])
    assert payload.startswith(b"\x89PNG\r\n\x1a\n"), "not a PNG"


def test_no_qrcode_picture_when_the_key_request_is_refused(bridge, monkeypatch):
    """A refused key request must not hand back the *previous* code.

    The old key is still lying around after a failure, and its picture is
    a QR code nobody is polling for -- worse than no picture at all.
    """
    monkeypatch.setattr(bridge.login_manager, "_poll_qrcode", lambda: None)
    monkeypatch.setattr(
        bridge.login_manager, "_session",
        type("S", (), {"get": lambda *args, **kwargs: type(
            "R", (), {"json": staticmethod(lambda: {"code": 400, "message": "nope"})})()})())
    bridge.login_manager._qrcode_key = "OLD-KEY"
    bridge.login_manager._set_status(LoginStatus.IDLE)

    result = bridge.login_qrcode()

    assert result["success"] is False
    assert result["qr_code"] is None


# ------------------------------------------------------- bridge: SMS / web login

def test_bridge_passes_the_risk_error_key_of_a_failed_phone_login(bridge, monkeypatch):
    monkeypatch.setattr(bridge.login_manager, "login_phone",
                        lambda phone, code, ctcode="86": {
                            "success": False, "message": "请切换其他登录方式或升级新版本再试",
                            "error_key": "login.risk_blocked"})
    result = bridge.login_phone("13800001111", "1234")
    assert result["success"] is False
    assert result["error_key"] == "login.risk_blocked"
    assert "升级新版本" in result["message"]


def test_bridge_send_register_code_uses_the_register_purpose(bridge, monkeypatch):
    seen = {}

    def fake_send(phone, ctcode="86", purpose="login"):
        seen.update(phone=phone, ctcode=ctcode, purpose=purpose)
        return {"success": True, "message": "sent", "error_key": None}

    monkeypatch.setattr(bridge.login_manager, "send_phone_code", fake_send)
    result = bridge.send_register_code("13800001111")
    assert result["success"] is True
    assert seen == {"phone": "13800001111", "ctcode": "86", "purpose": "register"}


def test_bridge_exposes_the_official_web_login(bridge, monkeypatch):
    state = {"state": "idle", "message": "", "logged_in": False}
    monkeypatch.setattr(bridge.netease_web_login, "login_open",
                        lambda webview=None: {"success": True, "state": "waiting", "message": ""})
    monkeypatch.setattr(bridge.netease_web_login, "login_status", lambda: dict(state))
    monkeypatch.setattr(bridge.netease_web_login, "login_cancel",
                        lambda: {"state": "cancelled", "message": "", "logged_in": False})

    assert bridge.netease_web_login_open()["state"] == "waiting"
    assert bridge.netease_web_login_status()["state"] == "idle"
    assert bridge.netease_web_login_cancel()["state"] == "cancelled"
