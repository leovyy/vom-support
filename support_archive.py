"""将客服问答和局部截图自动写入一个本机 Excel。"""

from dataclasses import asdict, dataclass
from io import BytesIO
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from PIL import Image
from support_workbook import LAYOUT_VERSION, write_bug_workbook, write_workbook


EVIDENCE_ID = re.compile(r"^[0-9a-f]{12}(?:-(?:desk|sent)-[0-9a-f]{8})?$")


@dataclass(frozen=True)
class AnswerRecord:
    case: str
    revision: int
    group: str
    people: str
    question: str
    answer: str
    writer: str
    version: str
    kind: str
    timestamp: float
    evidence: str = ""
    step_revision: int = 0


@dataclass(frozen=True)
class BugRecord:
    case: str
    group: str
    people: str
    question: str
    cause: str
    sources: str
    version: str
    reproduction: str
    status: str
    priority: str
    writer: str
    timestamp: float
    reply: str = ""


class SupportArchive:
    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / "魔之谷客服问答.xlsx"
        self.preview = self.root / "魔之谷客服问答（新排版）.xlsx"
        self.bug_path = self.root / "魔之谷源码问题待修复.xlsx"
        self.bug_preview = self.root / "魔之谷源码问题待修复（新排版）.xlsx"
        self.layout_marker = self.root / ".excel-layout"
        self.bug_marker = self.root / ".bug-layout"
        self.shots = self.root / "聊天截图"
        self.database = self.root / "qa.sqlite3"
        try:
            self.dirty = self.layout_marker.read_text(encoding="utf8").strip() != LAYOUT_VERSION
        except OSError:
            self.dirty = True
        self.bug_dirty = True

    @property
    def open_path(self):
        return self.preview if self.dirty and self.preview.is_file() else self.path

    @property
    def open_bug_path(self):
        return self.bug_preview if self.bug_dirty and self.bug_preview.is_file() else self.bug_path

    def write_bug(self, row):
        if not EVIDENCE_ID.fullmatch(row.case):
            raise ValueError("问题编号无效")
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TABLE IF NOT EXISTS bugs (case_id TEXT PRIMARY KEY, timestamp REAL, entry TEXT)")
            db.execute("INSERT OR REPLACE INTO bugs VALUES(?,?,?)",
                       (row.case, row.timestamp, json.dumps(asdict(row), ensure_ascii=False)))
        self.bug_dirty = True

    def write(self, row, captures=()):
        if not EVIDENCE_ID.fullmatch(row.case) or row.revision < 1:
            raise ValueError("问答案例编号无效")
        self.shots.mkdir(parents=True, exist_ok=True)
        shot = self.save_capture(row, captures)
        values = {**asdict(row), "evidence": shot}
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TABLE IF NOT EXISTS answers (case_id TEXT, revision INTEGER, timestamp REAL, entry TEXT, PRIMARY KEY(case_id,revision))")
            db.execute("INSERT OR REPLACE INTO answers VALUES(?,?,?,?)",
                       (row.case, row.revision, row.timestamp, json.dumps(values, ensure_ascii=False)))
        # Excel 被打开导致目标文件占用时，原始记录和截图已提交，稍后自动重试导出。
        self.dirty = True

    def save_capture(self, row, captures):
        frames = []
        for data in captures:
            if not data:
                continue
            with Image.open(BytesIO(data)) as source:
                frame = source.convert("RGB")
                frame.thumbnail((620, 380), Image.Resampling.LANCZOS)
                frames.append(frame)
        if not frames:
            return ""
        image = Image.new("RGB", (max(frame.width for frame in frames),
                         sum(frame.height for frame in frames) + (len(frames) - 1) * 8), "#f5f3eb")
        top = 0
        for frame in frames:
            image.paste(frame, (0, top))
            top += frame.height + 8
        target = self.shots / f"{row.case}-v{row.revision:03d}.png"
        image.save(target)
        return target.relative_to(self.root).as_posix()

    def flush(self):
        has_records = self.database.is_file()
        if not self.dirty and self.path.is_file() and (not has_records or self.path.stat().st_mtime_ns >= self.database.stat().st_mtime_ns):
            return True
        self.root.mkdir(parents=True, exist_ok=True)
        rows = []
        if has_records:
            with sqlite3.connect(self.database) as db:
                rows = [json.loads(row[0]) for row in db.execute("SELECT entry FROM answers ORDER BY timestamp DESC, revision DESC")]
        temporary = self.root / (uuid4().hex + ".xlsx")
        try:
            write_workbook(temporary, rows, self.root)
            try:
                temporary.replace(self.path)
            except PermissionError:
                # 原表被 Excel 占用时保留现场，先提供同一归档的新排版副本。
                try:
                    temporary.replace(self.preview)
                except PermissionError:
                    pass
                self.dirty = True
                return False
            self.layout_marker.write_text(LAYOUT_VERSION, encoding="utf8")
            self.dirty = False
            return True
        finally:
            temporary.unlink(missing_ok=True)

    def flush_bugs(self):
        if not self.bug_dirty and self.bug_path.is_file():
            return True
        if not self.database.is_file():
            return True
        try:
            with sqlite3.connect(self.database) as db:
                rows = [json.loads(row[0]) for row in db.execute("SELECT entry FROM bugs ORDER BY timestamp DESC")]
        except sqlite3.OperationalError:
            return True
        root = self.root
        root.mkdir(parents=True, exist_ok=True)
        temporary = root / (uuid4().hex + ".xlsx")
        try:
            write_bug_workbook(temporary, rows)
            try:
                temporary.replace(self.bug_path)
            except PermissionError:
                try:
                    temporary.replace(self.bug_preview)
                except PermissionError:
                    pass
                self.bug_dirty = True
                return False
            self.bug_marker.write_text("1", encoding="utf8")
            self.bug_dirty = False
            return True
        finally:
            temporary.unlink(missing_ok=True)
