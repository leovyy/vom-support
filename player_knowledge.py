"""客服知识缓存。正式版本变化后先停用，只有重新核实才继续引用。"""

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import os
from threading import RLock
from time import monotonic
import unicodedata
import urllib.request

from knowledge_release import active_release, checked_player_file, installation, project_package_stamp, read_json, signed_online, WINDOWS


ANDROID = "android-arm64"
SEED = ".build/vom-support/knowledge/verified-player-faq.json"
PRIVATE = re.compile(r"密码|验证码|订单号|身份证|角色名|到账|封号|充值失败|1[3-9]\d{9}|\d{17}[0-9Xx]")
OFFICIAL_SITE = "https://712.mu110.com/"


def normalized(text):
    # 保留内部的数字、小数点、区服和否定词，只有完全对应的问题才能直接命中。
    value = unicodedata.normalize("NFKC", text).casefold()
    return "".join(value.strip(" ?？！!。\t").split())


@dataclass(frozen=True)
class KnowledgeStatus:
    headline: str
    changed: bool = False
    pending: dict | None = None


class PlayerKnowledge:
    def __init__(self, runtime):
        self.runtime = runtime
        self.path = runtime / "knowledge/verified-answers.json"
        self.lock = RLock()
        self.project = None
        self.active = None
        self.policies = {}
        self.stamp = None
        self.detected = None
        self.known_online = {}
        self.site_verified = False
        self.points = {}
        self.next_check = {}
        self.checked = 0.0
        self.proofs = {}

    def load(self):
        try:
            data = read_json(self.path)
            return data.get("points", {}) if data.get("project") == str(self.project) else {}
        except (OSError, ValueError, AttributeError):
            return {}

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps({"project": str(self.project), "points": self.points}, ensure_ascii=False,
                                   indent=2), encoding="utf-8")
        temp.replace(self.path)

    def invalidate(self):
        with self.lock:
            self.checked = 0

    def formal(self):
        win = self.policies.get(WINDOWS)
        return bool(self.active and win and self.active.release == win["releaseId"] and
                    self.active.digest == win["manifestSha256"].lower())

    def refresh(self, root, allow_review=True):
        project = Path(root).resolve() if root else None
        if not project or not project.is_dir():
            with self.lock:
                self.active = None
                self.checked = 0
            return KnowledgeStatus("配置项目目录后自动核对玩家包")
        game, settings = installation(project)
        active = active_release(game, settings)
        policies = {platform: policy for platform in (WINDOWS, ANDROID)
                    if (policy := signed_online(settings, platform)) is not None}
        records = project_package_stamp(project)
        try:
            seed = read_json(project / SEED)["points"]
        except (OSError, ValueError, KeyError, TypeError):
            seed = []
        site_valid = False
        if policies and any(isinstance(row, dict) and (row.get("proof") or {}).get("site") == OFFICIAL_SITE for row in seed):
            try:
                with urllib.request.urlopen(OFFICIAL_SITE, timeout=4) as page:
                    site_valid = page.geturl().startswith(OFFICIAL_SITE) and "魔之谷" in page.read(16384).decode("utf-8")
            except (OSError, ValueError):
                pass
        stamp = (str(project), active.digest if active else "",
                 tuple((key, value["releaseId"], value["manifestSha256"]) for key, value in policies.items()), records)
        with self.lock:
            previous = self.stamp
            if self.project != project:
                self.project = project
                self.points = self.load()
                self.next_check.clear()
                self.detected = None
                self.known_online.clear()
            self.active, self.policies, self.stamp = active, policies, stamp
            self.site_verified = site_valid
            self.checked = monotonic()
            observed = (active.digest if active else self.detected[0] if self.detected else "", records)
            latest = {platform: policy["manifestSha256"] for platform, policy in policies.items()}
            changed = self.detected is not None and (self.detected != observed or any(
                platform in self.known_online and self.known_online[platform] != digest for platform, digest in latest.items()))
            self.detected = observed
            self.known_online.update(latest)
            # 查询暂不可用时停用缓存。只在确实看到版本变化时提醒，断网恢复本身不当作发包。
            if previous != stamp:
                self.next_check.clear()
                self.proofs.clear()
            before = json.dumps(self.points, ensure_ascii=False, sort_keys=True)
            for row in seed:
                if isinstance(row, dict) and isinstance(row.get("id"), str) and "proof" in row:
                    self.points.setdefault(row["id"], {**row, "seed": True})
            marker = self.marker()
            for identifier, point in list(self.points.items()):
                if point.get("proof", {}).get("classes") and self.formal():
                    measured = self.player_classes()
                    if measured and measured != point["proof"]["classes"]:
                        self.points[identifier] = {"id": identifier, "deleted": True}
                        continue
                if self.proven(point):
                    point["verified"] = marker
                elif point.get("verified") == marker:
                    point.pop("verified", None)
            if before != json.dumps(self.points, ensure_ascii=False, sort_keys=True):
                self.save()
            pending = next((dict(point) for point in self.points.values()
                            if allow_review and self.formal() and point.get("question") and point.get("verified") != marker and
                            (point.get("seed") or len(point.get("seen", [])) >= 3) and
                            monotonic() > self.next_check.get(point["id"], 0)), None)
            if pending:
                # 人工处理或模型网络异常时按批复查，避免每轮重复发同一条请求。
                self.next_check[pending["id"]] = monotonic() + 300
            release = active.release if active else "待识别"
            live = policies.get(WINDOWS, {}).get("releaseId", "待核对")
            count = sum(point.get("verified") == marker for point in self.points.values())
            status = f"玩家包 {release} · 正式渠道 {live} · 已核验知识 {count} 条"
            if changed:
                status = "检测到玩家包版本变化，已启动知识复查 · " + status
            return KnowledgeStatus(status, changed, pending)

    def marker(self):
        return sha256(repr(self.stamp).encode("utf-8")).hexdigest() if self.stamp else ""

    def proven(self, row):
        proof = row.get("proof") or {}
        if proof.get("site") and (proof["site"] != OFFICIAL_SITE or not self.site_verified):
            return False
        required = proof.get("platforms", ())
        if any(platform not in self.policies for platform in required):
            return False
        needs_package = any(proof.get(field) for field in ("files", "classes", "release"))
        if needs_package and not self.formal():
            return False
        if proof.get("release") and (proof["release"] != self.active.digest or proof.get("epoch") != self.marker()):
            return False
        if proof.get("classes"):
            if self.player_classes() == proof["classes"]:
                return True
            # 当前包与人工验收的签名文件完全相同时，即使本机尚未随新版启动也可复用验收结果。
            if not proof.get("files"):
                return False
        for path, digest in (proof.get("files") or {}).items():
            if self.active.files.get(path) != digest:
                return False
            try:
                file = self.active.root / path
                stamp = (self.active.digest, path, file.stat().st_mtime_ns, file.stat().st_size)
            except OSError:
                return False
            if stamp not in self.proofs:
                if len(self.proofs) >= 96:
                    self.proofs.clear()
                self.proofs[stamp] = checked_player_file(self.active, path)
            if self.proofs[stamp] != digest:
                return False
        return bool(required or proof.get("files") or proof.get("release"))

    def player_classes(self):
        if not self.formal():
            return None
        executable = os.environ.get("VOM_DESKTOP_HOST")
        relative = "Program/dll/Client.Main.dll"
        digest = self.active.files.get(relative)
        if not executable or not digest or not Path(executable).is_file():
            return None
        key = self.active.digest, "classes"
        if key not in self.proofs:
            if checked_player_file(self.active, relative) != digest:
                return None
            try:
                process = subprocess.run([executable, "--read-player-classes", str((self.active.root / relative).parent), digest],
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10,
                                         creationflags=subprocess.CREATE_NO_WINDOW)
                measured = json.loads(process.stdout) if process.returncode == 0 else None
                if isinstance(measured, list) and all(isinstance(name, str) for name in measured):
                    self.proofs[key] = measured
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass
        return self.proofs.get(key)

    def hit(self, text):
        if len(text) > 140 or PRIVATE.search(text):
            return None
        key = normalized(text)
        with self.lock:
            if monotonic() - self.checked > 90 or WINDOWS not in self.policies:
                return None
            for row in self.points.values():
                if (row.get("verified") != self.marker() or not self.proven(row) or
                    key not in {normalized(value) for value in [row["question"], *row.get("aliases", [])]}):
                    continue
                return dict(kind="reply", question=text, reply=row["answer"], version=self.policies[WINDOWS]["releaseId"],
                            note="命中已核验的玩家包知识点。" + row.get("basis", ""),
                            sources=[row.get("basis", "当前正式玩家包")], modelCompleted=True,
                            modelMode="knowledge", knowledgeHit=True)
        return None

    def hints(self, question):
        # 同题未核验候选只给模型作为检索线索，不作为直接答案返回。
        key = normalized(question)
        with self.lock:
            return [row["question"] for row in self.points.values() if row.get("question") and
                    len(row.get("seen", [])) >= 3 and normalized(row["question"]) == key][:1]

    def observe(self, case, question, result, release_marker):
        # 重复答复只形成候选。需要正式玩家包证据或覆盖该问题的实测才能直接命中。
        evidence = result.get("sourceDetails") or []
        verified_test = result.get("reproduction") or {}
        answer = result.get("reply", "")
        if (not evidence or not result.get("modelCompleted") or result.get("kind") != "reply" or
                not 6 <= len(question) <= 100 or not 6 <= len(answer) <= 450 or PRIVATE.search(question + answer)):
            return
        identifier = "learned-" + sha256(normalized(question).encode()).hexdigest()[:24]
        with self.lock:
            if not self.formal() or release_marker != self.marker():
                return
            row = self.points.get(identifier, {})
            if normalized(answer) != normalized(row.get("answer", "")):
                row = {"id": identifier, "question": question, "answer": answer, "seen": [], "proof": {}}
            sightings = row.get("seen", [])
            if case in sightings or len(sightings) >= 3:
                return
            row["seen"] = [*sightings, case]
            row["basis"] = "；".join(str(value.get("title", "")) for value in evidence[:4])
            if (len(row["seen"]) >= 3 and verified_test.get("state") == "Succeeded" and
                    verified_test.get("playerRelease") == self.active.release and result.get("cacheValidatedScope")):
                row["proof"] = {"release": self.active.digest, "epoch": release_marker}
                row["verified"] = release_marker
            self.points[identifier] = row
            if len(self.points) > 300:
                oldest = next((key for key, value in self.points.items() if not value.get("seed") and key != identifier), None)
                if oldest:
                    self.points.pop(oldest)
            self.save()

    def finish_review(self, point, result, release_marker):
        with self.lock:
            if release_marker != self.marker() or not self.formal() or not result.get("modelCompleted"):
                return
            current = self.points.get(point["id"])
            if current != point or not result.get("sourceDetails"):
                return
            # 新版证据不足则保持隔离。有版本实测且结论已变，删除旧知识点并清空累计次数。
            reproduced = result.get("reproduction") or {}
            if (reproduced.get("state") == "Succeeded" and reproduced.get("playerRelease") == self.active.release and
                    result.get("cacheValidatedScope") and result.get("kind") == "reply"):
                if normalized(result.get("reply", "")) != normalized(current.get("answer", "")):
                    self.points.pop(point["id"], None)
                    # 保留删除标记，防止下次从旧的同事资料清单重新导入。
                    self.points[point["id"]] = {"id": point["id"], "deleted": True}
                else:
                    current["proof"] = {"release": self.active.digest, "epoch": release_marker}
                    current["verified"] = release_marker
                self.save()
