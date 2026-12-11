"""只读识别项目玩家包与正式渠道，复用玩家包已有的信任配置。"""

import base64
import ctypes as c
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import http.client
import json
from pathlib import Path
import re
import ssl
import struct
from urllib.parse import urlsplit


DIGEST = re.compile(r"[a-fA-F0-9]{64}\Z")
WINDOWS = "windows-x64-dx"
INSTALLATION = "player-installation.json"
PROJECT_CONFIG = ".build/vom-support/floating/player-package.json"
RELEASE_SLOTS = ("Windows", "Android", "Online/Windows", "Online/Server", "Server")


@dataclass(frozen=True)
class PlayerRelease:
    release: str
    digest: str
    root: Path
    files: dict
    source: dict
    version: str = ""


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def installation(project):
    try:
        configured = Path(read_json(project / PROJECT_CONFIG)["gameRoot"])
        if configured.is_absolute() and (configured.parent / INSTALLATION).is_file():
            return configured, read_json(configured.parent / INSTALLATION)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    # 同事只设置项目根目录时，优先复用项目打包留下的公开玩家信任配置。
    for slot in ("Online/Windows", "Windows"):
        for file in (project / "Latest" / slot).glob(f"*/{INSTALLATION}"):
            try:
                settings = read_json(file)
                base = Path(settings["root"])
                return (file.parent / base).resolve(), settings
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return None, None


def verified_payload(raw, settings):
    # 玩家发布签名是 ES256-P1363。用 Windows CNG 验证原始载荷，不执行包内程序。
    envelope = json.loads(raw)
    key_id = envelope["keyId"]
    if envelope["envelopeVersion"] != 1 or envelope["algorithm"] != "ES256-P1363" or not re.fullmatch(r"[\w-]{1,80}", key_id, re.ASCII):
        raise ValueError("玩家包签名格式无效")
    payload = base64.b64decode(envelope["payloadBase64"], validate=True)
    signature = base64.b64decode(envelope["signatureBase64"], validate=True)
    pem = settings["trustedPublicKeys"][key_id]
    key = base64.b64decode("".join(line for line in pem.splitlines() if not line.startswith("-----")), validate=True)
    prefix = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d03010703420004")
    if len(signature) != 64 or len(key) != len(prefix) + 64 or not key.startswith(prefix):
        raise ValueError("玩家包公钥或签名长度无效")
    crypto = c.WinDLL("bcrypt")
    handle = c.c_void_p()
    public_key = c.c_void_p()
    digest = sha256(f"PoooMu.Update.v1\nES256-P1363\n{key_id}\n".encode() + payload).digest()
    blob = struct.pack("<II", 0x31534345, 32) + key[len(prefix):]
    if crypto.BCryptOpenAlgorithmProvider(c.byref(handle), c.c_wchar_p("ECDSA_P256"), None, 0):
        raise OSError("无法打开 Windows 签名校验")
    try:
        if crypto.BCryptImportKeyPair(handle, None, c.c_wchar_p("ECCPUBLICBLOB"), c.byref(public_key), blob, len(blob), 0):
            raise ValueError("无法读取游戏发布公钥")
        if crypto.BCryptVerifySignature(public_key, None, digest, len(digest), signature, len(signature), 0):
            raise ValueError("玩家发布签名不匹配")
    finally:
        if public_key:
            crypto.BCryptDestroyKey(public_key)
        crypto.BCryptCloseAlgorithmProvider(handle, 0)
    return json.loads(payload)


def active_release(game, settings):
    if not game or not settings:
        return None
    try:
        active = read_json(game / "state/active.json")["current"]
        digest = active["manifestSha256"].lower()
        directory = active["directoryName"]
        if not DIGEST.fullmatch(digest) or not re.fullmatch(r"[a-f0-9]{32}", directory):
            return None
        raw = (game / "state/manifests" / (digest + ".json")).read_bytes()
        if sha256(raw).hexdigest() != digest:
            return None
        manifest = verified_payload(raw, settings)
        if manifest["releaseId"] != active["releaseId"] or manifest["platform"] != WINDOWS:
            return None
        root = (game / "releases" / directory).resolve()
        if root.parent != (game / "releases").resolve():
            return None
        return PlayerRelease(active["releaseId"], digest, root,
                             {item["path"]: item["sha256"].lower() for item in manifest["files"]},
                             manifest["source"], manifest["appVersion"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def signed_online(settings, platform=WINDOWS):
    # 证书指纹与签名公钥均来自玩家安装本身。请求只读取公开的正式渠道，不发生游戏登录。
    if not settings:
        return None
    for location in (settings.get("baseUrl"), *(settings.get("alternateBaseUrls") or ())):
        try:
            url = urlsplit(location)
            origin = f"{url.scheme}://{url.netloc}"
            allowed = {value.rstrip("/") for value in settings.get("allowedOrigins", ())}
            if url.scheme != "https" or not url.hostname or url.username or origin not in allowed:
                continue
            pins = settings.get("certificatePins") or {}
            configured = str(pins.get(origin) or pins.get(origin + "/") or "").lower()
            pins_for_origin = tuple(segment.strip() for segment in configured.split(";") if segment.strip())
            context = ssl._create_unverified_context() if pins_for_origin else ssl.create_default_context()
            con = http.client.HTTPSConnection(url.hostname, url.port or 443, timeout=4, context=context)
            try:
                con.connect()
                if pins_for_origin and not matches_pins(con.sock.getpeercert(binary_form=True), pins_for_origin):
                    continue
                con.request("GET", f"/api/client-updates/v1/channels/stable/{platform}", headers={"Cache-Control": "no-cache"})
                response = con.getresponse()
                if response.status != 200:
                    continue
                policy = verified_payload(response.read(262_144), settings)
                if policy["platform"] != platform or policy["channel"] != "stable" or not DIGEST.fullmatch(policy["manifestSha256"]):
                    continue
                expires = datetime.fromisoformat(policy["expiresAtUtc"].replace("Z", "+00:00"))
                if expires <= datetime.now(timezone.utc):
                    continue
                return policy
            finally:
                con.close()
        except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
            continue
    return None


def matches_pins(certificate, pins):
    digest = sha256(certificate).hexdigest()
    if any(pin.removeprefix("cert:").replace(":", "") == digest for pin in pins):
        return True
    # 对应玩家安装配置的 SPKI pin。读取 X.509 TBSCertificate 中的原始 SubjectPublicKeyInfo 字节。
    def element(start):
        length = certificate[start + 1]
        data = start + 2
        if length & 0x80:
            size = length & 0x7f
            if not 1 <= size <= 4 or data + size > len(certificate):
                raise ValueError("证书包长度无效")
            length = int.from_bytes(certificate[data:data + size], "big")
            data += size
        if data + length > len(certificate):
            raise ValueError("证书字段长度无效")
        return data, data + length

    try:
        tbs, _ = element(0)
        field, _ = element(tbs)
        if certificate[field] == 0xa0:
            _, field = element(field)
        for _ in range(5):
            _, field = element(field)
        _, end = element(field)
        spki = sha256(certificate[field:end]).hexdigest()
        return any(pin.startswith("spki:") and pin[5:].replace(":", "") == spki for pin in pins)
    except (IndexError, ValueError):
        return False


def project_package_stamp(project):
    # 本地打包清单用于触发复查和提示，并不证明某候选已部署到线上。
    records = []
    for slot in RELEASE_SLOTS:
        try:
            file = project / "Latest" / slot / ".mu-latest.json"
            raw = file.read_bytes()
            record = json.loads(raw.decode("utf-8-sig"))
            records.append((slot, str(record.get("Version") or record.get("version") or ""), sha256(raw).hexdigest()))
        except (OSError, ValueError):
            continue
    return tuple(records)


def checked_player_file(release, relative):
    expected = release.files.get(relative)
    if not expected:
        return None
    try:
        file = (release.root / relative).resolve(strict=True)
        if not file.is_relative_to(release.root):
            return None
        with file.open("rb") as stream:
            from hashlib import file_digest
            return expected if file_digest(stream, "sha256").hexdigest() == expected else None
    except OSError:
        return None
