"""
檔案操作，集中管理（見規格書 §3、§4、§10、§11）。

核心保證：
- 對「目的地」（Google Drive 電腦版的資料夾）只用 `shutil.copy2` 與 `Path.mkdir`，
  完全不含刪除／移動指令。
- 唯一的刪除函式 `safe_delete_in_temp()` 會先驗證路徑位於 TEMP_DIR 底下，
  不是就拒絕執行（刪除圍籬）。
- 所有會碰觸磁碟 I/O 的函式皆為同步函式，呼叫端須以 `asyncio.to_thread()`
  執行，避免阻塞 asyncio 事件迴圈（規格書 §3 架構準則）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger("photo-bot.storage")

try:
    from PIL import Image
    from PIL.ExifTags import TAGS
except ImportError:  # Pillow 未安裝時仍可 import 本模組（EXIF 功能退化）
    Image = None
    TAGS = None

# iPhone「以檔案傳送」的原檔是 HEIC，Pillow 本身打不開，必須註冊 pillow-heif
# 才讀得到裡面的 EXIF 拍攝時間。沒裝也不影響程式運作，只是 HEIC 會退回用
# 接收時間命名（規格書 §10 的時間來源優先序會少一層）。
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
    HEIC_SUPPORTED = True
except Exception:  # noqa: BLE001 - 套件缺失或註冊失敗都只是功能退化
    HEIC_SUPPORTED = False


# ── 檔名 ────────────────────────────────────────────

EXIF_SUB_IFD_TAG = 0x8769       # 指向 Exif 子標籤頁的指標標籤
TAG_DATETIME_ORIGINAL = 0x9003  # DateTimeOriginal（實際拍攝時間，存在子標籤頁）
TAG_DATETIME = 0x0132           # DateTime（根標籤頁的修改時間，退而求其次）


def _parse_exif_datetime(value) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.strptime(str(value).strip(), "%Y:%m:%d %H:%M:%S")
    except (ValueError, TypeError):
        return None


def read_exif_datetime(file_path: Path) -> Optional[datetime]:
    """
    讀取照片的 EXIF 拍攝時間（規格書 §10）。讀不到、損毀或非圖片一律回傳 None。

    重要：標準相機／手機（iOS/Android）把 `DateTimeOriginal`（0x9003）存在
    **Exif 子標籤頁**（ExifSubIFD，由根標籤頁的 0x8769 指向），而不是根標籤頁。
    因此必須先用 `getexif().get_ifd(0x8769)` 進到子頁去讀，只掃根標籤頁永遠讀不到。
    子頁讀不到時，才退而求其次用根標籤頁的 DateTime（0x0132）。
    """
    if Image is None:
        return None
    try:
        with Image.open(file_path) as img:
            exif = img.getexif()
            if not exif:
                return None

            # 1) 首選：Exif 子標籤頁的 DateTimeOriginal（實際拍攝時間）
            try:
                sub_ifd = exif.get_ifd(EXIF_SUB_IFD_TAG)
            except Exception:
                sub_ifd = {}
            if sub_ifd:
                dt = _parse_exif_datetime(sub_ifd.get(TAG_DATETIME_ORIGINAL))
                if dt is not None:
                    return dt

            # 2) 相容退回：少數檔案可能把 DateTimeOriginal 放在根標籤頁
            dt = _parse_exif_datetime(exif.get(TAG_DATETIME_ORIGINAL))
            if dt is not None:
                return dt

            # 3) 最後退回：根標籤頁的 DateTime（修改時間，聊勝於無）
            return _parse_exif_datetime(exif.get(TAG_DATETIME))
    except Exception:
        return None


def calculate_md5(file_path: Path) -> str:
    """計算檔案內容的 MD5 雜湊值 (DNA)，用於精準去重。"""
    md5 = hashlib.md5()
    try:
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                md5.update(chunk)
        return md5.hexdigest()
    except Exception:
        return ""


FINGERPRINT_LENGTH = 8


def content_fingerprint(file_path: Path) -> Optional[str]:
    """
    以檔案內容算出照片指紋（MD5 前 8 碼）。讀不到回傳 None。

    ⚠️ 指紋**必須來自內容雜湊**，不可以是 Telegram 識別碼的子字串。
    實測踩過的坑：原本取 `file_unique_id[-8:]`，結果 24 張照片裡有 23 張的
    指紋都是 `aaifkivc`——`file_unique_id` 是 base64 編碼的結構，變動的部分
    在**前面**，後面是固定的類型／資料中心標記，取後 8 碼幾乎等於取到常數。
    同一秒收到的照片於是全部撞名，一路 `_(2)`、`_(3)`、`_(4)` 疊上去。

    改用內容雜湊還有一個額外好處：同一張照片就算使用者重新從相簿傳一次
    （Telegram 會發給它不同的 file_unique_id），內容相同就會得到相同的指紋，
    「重複上傳」在檔名層次依然看得出來。
    """
    md5_hex = calculate_md5(file_path)
    return md5_hex[:FINGERPRINT_LENGTH] if md5_hex else None


# 檔名格式：YYYYMMDD_HHMMSS_{8碼指紋}[_(2)].副檔名
_FINGERPRINT_IN_NAME = re.compile(r"_([0-9a-f]{%d})(?:_\(\d+\))?$" % FINGERPRINT_LENGTH)


def extract_fingerprint(filename: str) -> Optional[str]:
    """從既有檔名反查出指紋。認不出格式（例如使用者自己放進去的檔案）回傳 None。"""
    m = _FINGERPRINT_IN_NAME.search(Path(filename).stem)
    return m.group(1) if m else None


def scan_existing_fingerprints(dest_dir: Path) -> dict:
    """
    掃描目的地資料夾，取出所有已存在照片的「指紋 → 檔案大小集合」。

    用途：判斷「這張照片相簿裡是不是已經有了」。**不能只靠檔名相同來判斷**——
    檔名的時間戳部分在讀不到 EXIF 時會退回接收時間，同一張照片分兩次上傳
    會得到不同的時間戳（實測 69 張裡有 62 張如此，因為 Telegram 壓縮版的
    EXIF 會被剝掉），檔名自然不同，重複就漏掉了。指紋才是穩定的那一半。

    **為何要一併記檔案大小**：指紋只取 MD5 前 8 個十六進位字元＝32 bits，
    理論上兩張不同的照片有極小機率撞到同一個指紋。若因此誤判為重複而略過
    複製，那張**全新的照片就不會被存**，違反「照片不遺失」的第一原則。
    加上「大小也要完全相同」這個條件後，誤判機率趨近於零，而檔案大小在
    列目錄時本來就拿得到（`os.scandir` 會一併帶回），不需要額外的 I/O。

    整個資料夾只掃一次、結果快取起來重複使用；對網芳而言列目錄是昂貴操作，
    不可以每張照片都掃一遍。
    """
    dest_dir = Path(dest_dir)
    found: dict = {}
    if not dest_dir.exists():
        return found
    try:
        with os.scandir(dest_dir) as it:
            for entry in it:
                if not entry.is_file():
                    continue
                try:
                    size = entry.stat().st_size
                except OSError:
                    size = None
                # 文件保留原檔名，重複判斷看「檔名＋大小」（V2 §3.1）
                keys = [doc_dup_key(entry.name)]
                fp = extract_fingerprint(entry.name)
                if fp:
                    keys.append(fp)
                for key in keys:
                    sizes = found.setdefault(key, set())
                    if size is not None:
                        sizes.add(size)
    except OSError:
        pass  # 列目錄失敗（權限、網芳斷線）就當作沒有既有檔案，不影響上傳
    return found


def index_existing(dest_dir: Path) -> dict:
    """資料夾裡原有的檔案：(指紋或檔名, 大小) → 路徑。判斷標準跟 scan_existing_fingerprints 一樣。"""
    found: dict = {}
    try:
        with os.scandir(Path(dest_dir)) as it:
            for entry in it:
                try:
                    if entry.is_file():
                        size = entry.stat().st_size
                        found.setdefault((existing_key(entry.name), size), Path(entry.path))
                except OSError:
                    continue
    except OSError:
        pass  # 資料夾還不存在、或列不出來：當作沒有
    return found


def existing_key(filename: str) -> str:
    return extract_fingerprint(filename) or doc_dup_key(filename)


DOC_NAME_SEP = "~"  # 文件暫存檔名＝{file_id}~{原檔名}；file_id 是 base64url，不會有 ~


def doc_dup_key(filename: str) -> str:
    """文件的重複判斷鍵（跟照片指紋放在同一個 dict，加前綴避免撞到）。"""
    return "name:" + filename.lower()


def safe_filename(name: str) -> str:
    """把 Telegram 帶來的原檔名變成 Windows 能用的檔名（不合法字元換成 _）。"""
    cleaned = "".join("_" if c in INVALID_FOLDER_CHARS or ord(c) < 32 else c for c in name).strip().rstrip(".")
    if len(cleaned) > 150:  # 太長就截主檔名、保留副檔名
        suffix = Path(cleaned).suffix[:10]
        cleaned = cleaned[:150 - len(suffix)] + suffix
    return cleaned or "file"


def looks_like_duplicate(known: dict, fingerprint: Optional[str], size: Optional[int]) -> bool:
    """
    這張照片是否已經在目的地資料夾裡了。

    必須**指紋與檔案大小都吻合**才算重複——只比指紋有極小的誤判機率，
    而誤判會導致一張全新的照片被略過不存（見 `scan_existing_fingerprints`）。
    """
    if not fingerprint or fingerprint not in known:
        return False
    sizes = known[fingerprint]
    if not sizes or size is None:
        return False  # 大小資訊不齊時寧可當作「不是重複」，照常複製
    return size in sizes


def build_filename(
    received_time: datetime,
    ext: str = ".jpg",
    source_path: Optional[Path] = None,
    use_exif: bool = True,
    fingerprint: Optional[str] = None,
) -> str:
    """
    產生檔名：優先採 EXIF 拍攝時間，讀不到才回退為接收時間（見規格書 §10）。
    字尾為相片的**永久指紋**：檔案內容的 MD5 前 8 碼（見 `content_fingerprint`）。
    同一張照片無論何時傳送、以什麼方式傳送，只要內容一樣就得到一樣的檔名。
    格式：YYYYMMDD_HHMMSS_指紋.jpg

    `fingerprint` 可由呼叫端預先算好傳入（避免「兩邊都存」時對同一個檔案重複
    計算兩次雜湊）；沒給就在這裡從 `source_path` 現算。

    ⚠️ 指紋來源的兩條禁忌：
    - **不可用 `file_id`**：Telegram 明訂它會隨 bot 與時間變動，拿會變的東西
      當「永久指紋」自我矛盾。
    - **不可截取 `file_unique_id` 的子字串**：實測 24 張照片有 23 張撞出同一個
      指紋，原因見 `content_fingerprint` 的說明。
    """
    ts = None
    if use_exif and source_path is not None:
        ts = read_exif_datetime(source_path)
    if ts is None:
        ts = received_time

    tag = fingerprint
    if not tag and source_path is not None and Path(source_path).exists():
        tag = content_fingerprint(source_path)
    if not tag:
        # 連檔案都讀不到時的最後退路：用接收時間的微秒，至少同批不會互相覆蓋
        tag = f"{received_time.microsecond:06d}"

    return f"{ts.strftime('%Y%m%d_%H%M%S')}_{tag.lower()}{ext}"


def unique_destination(dest_dir: Path, filename: str) -> Path:
    """避免撞名：已存在就自動改名另存（加流水號），絕不覆蓋。"""
    def taken(p: Path) -> bool:
        return os.path.normcase(p) in _reserved or p.exists()

    dest_dir = Path(dest_dir)
    candidate = dest_dir / filename
    if not taken(candidate):
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    n = 2
    while True:
        candidate = dest_dir / f"{stem}_({n}){suffix}"
        if not taken(candidate):
            return candidate
        n += 1


# ── 資料夾 / 路徑 ────────────────────────────────────

INVALID_FOLDER_CHARS = '/\\:*?"<>|'

MAX_FOLDER_NAME_LENGTH = 100

# Windows 保留的裝置名稱，不能拿來當資料夾名
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class FolderNameError(ValueError):
    """
    資料夾名稱不符合命名規則。

    例外訊息是**要直接回覆給使用者看的中文說明**，故一律寫成長輩看得懂的句子，
    不揭露技術細節（規格書 §2「對家人友善」）。
    """


def _has_control_char(text: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in text)


def validate_folder_name(name: str) -> str:
    """
    檢查使用者輸入的資料夾名稱能不能安全地當成 Windows 路徑的一段。
    合格則回傳去掉頭尾空白的名稱；不合格則丟 `FolderNameError`，訊息可直接回覆使用者。

    **刻意「檢查並退回」而不是「靜默修正」**：使用者打的名字就是他要的相簿名。
    實測踩過的坑是使用者輸入 `2026-07-025大量測試` 時中間夾了一個換行字元
    （手機輸入法斷行或複製貼上帶進來的），Windows 直接回 WinError 123
    「檔案名稱、目錄名稱或磁碟區標籤語法錯誤」而讓整個流程中斷。若改成自動把
    換行換成空白，會產生一個 `2026-07-0 25大量測試` 這種使用者沒預期的資料夾，
    日後也對不上——明確請他改名比較不會出錯。
    """
    if name is None:
        raise FolderNameError("資料夾名稱不能是空的，請重新輸入")

    if _has_control_char(name):
        raise FolderNameError(
            "資料夾名稱裡不能有換行，請把名稱打在同一行之後再傳一次\n"
            "（如果是複製貼上的，貼上時可能不小心帶進了換行）"
        )

    cleaned = name.strip()
    if not cleaned:
        raise FolderNameError("資料夾名稱不能是空的，請重新輸入")
    if not any(c.isprintable() and not c.isspace() for c in cleaned):
        raise FolderNameError("這個名稱看不到任何字，請重新輸入")

    bad = sorted({c for c in cleaned if c in INVALID_FOLDER_CHARS})
    if bad:
        raise FolderNameError(
            f"資料夾名稱裡不能有這些符號：{' '.join(bad)}\n請換一個名字再傳一次"
        )

    if len(cleaned) > MAX_FOLDER_NAME_LENGTH:
        raise FolderNameError(f"資料夾名稱太長了（最多 {MAX_FOLDER_NAME_LENGTH} 個字），請取短一點")

    if cleaned.endswith("."):
        raise FolderNameError("資料夾名稱的結尾不能是「.」，請換一個名字再傳一次")

    if cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        raise FolderNameError(f"「{cleaned}」是電腦的保留名稱，不能當資料夾名，請換一個")

    return cleaned


def sanitize_folder_name(name: str) -> str:
    """
    把字串強制整理成安全的路徑片段，**不會失敗**。

    這是給「不該因為名稱不漂亮就中斷」的內部用途使用的（例如用成員姓名組出
    暫存資料夾名）。使用者親手輸入的資料夾名稱請改用 `validate_folder_name()`，
    那條路要明確退回請他改名，而不是靜默改掉他取的名字。
    """
    if not name:
        return ""
    # 控制字元（換行、Tab…）一律視為空白：留著必定讓 Windows 拒絕整條路徑
    cleaned = "".join(" " if (ord(c) < 32 or ord(c) == 127) else c for c in name)
    cleaned = "".join(c for c in cleaned if c not in INVALID_FOLDER_CHARS)
    cleaned = " ".join(cleaned.split())          # 連續空白收斂，並去掉頭尾
    cleaned = cleaned[:MAX_FOLDER_NAME_LENGTH]
    cleaned = cleaned.rstrip(". ")               # Windows 不允許結尾是點或空白
    if cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        cleaned += "_"
    return cleaned


def ensure_dir(path: Path) -> None:
    Path(path).mkdir(parents=True, exist_ok=True)


def user_temp_dir(temp_root: Path, telegram_id: int, name: str) -> Path:
    safe_name = sanitize_folder_name(name) or "使用者"
    return Path(temp_root) / f"{telegram_id}_{safe_name}"


def session_temp_dir(user_dir: Path, timestamp: datetime, folder_name: str) -> Path:
    safe_folder = sanitize_folder_name(folder_name) or "未命名資料夾"
    stamp = timestamp.strftime("%Y%m%d_%H%M")
    return Path(user_dir) / f"{stamp}_{safe_folder}"


SESSION_INFO_FILENAME = "_session_info.json"


RECEIVED_FILENAME = "_received.jsonl"  # 收到哪些、哪些已經下載完
INTERNAL_FILENAMES = {SESSION_INFO_FILENAME, RECEIVED_FILENAME}  # 暫存子夾裡不是照片的檔案


def note_received(session_dir: Path, file_id: str, original_name: Optional[str] = None) -> None:
    """
    一收到就記下來，再去下載。Telegram 那邊已經當作送達、不會再送第二次，
    還沒下載完就被關掉的話，沒有這份紀錄就沒有任何人知道少了（12/27 實測 31 張剩 6 張）。
    """
    _append_received(session_dir, {"got": file_id, "name": original_name})


def note_downloaded(session_dir: Path, file_id: str) -> None:
    _append_received(session_dir, {"done": file_id})


_received_lock = threading.Lock()  # 好幾張同時下載完會同時寫，Windows 的附加寫入會互相蓋掉


def _append_received(session_dir: Path, row: dict) -> None:
    ensure_dir(session_dir)
    with _received_lock, open(Path(session_dir) / RECEIVED_FILENAME, "a", encoding="utf-8") as f:
        # 前面也換行：上次被關掉時可能只寫了半行，直接接上去會連這一行都讀不出來
        f.write("\n" + json.dumps(row, ensure_ascii=False) + "\n")


def temp_file_id(path: Path) -> str:
    """暫存檔名 {file_id}.jpg 或 {file_id}~{原檔名} 裡的 file_id。"""
    return Path(path).name.split(DOC_NAME_SEP)[0].split(".")[0]


def missing_downloads(session_dir: Path) -> list:
    """收到了但還沒下載完的：[(file_id, 原檔名或 None)]。"""
    try:
        lines = (Path(session_dir) / RECEIVED_FILENAME).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    got: dict = {}
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue  # 被關掉時只寫了半行
        if "got" in row:
            got.setdefault(row["got"], row.get("name"))
        else:
            got.pop(row.get("done"), None)
    return list(got.items())


def write_session_info(session_dir: Path, info: dict) -> None:
    """
    在暫存子夾裡記一份側車檔，記錄這次上傳的目的地／資料夾／上傳者。
    暫存資料夾名稱本身只帶得動資料夾名，記不下「選了哪個目的地」；
    程式中斷後若沒有這份資訊，復原時就只能用預設值瞎猜，可能補送到錯的地方
    （見規格書 §4.3 中斷復原策略）。
    """
    ensure_dir(session_dir)
    (Path(session_dir) / SESSION_INFO_FILENAME).write_text(
        json.dumps(info, ensure_ascii=False), encoding="utf-8"
    )


def read_session_info(session_dir: Path) -> Optional[dict]:
    p = Path(session_dir) / SESSION_INFO_FILENAME
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


# ── 複製（含重試）────────────────────────────────────

@dataclass
class CopyResult:
    success: bool
    dest_path: Optional[Path] = None
    error: Optional[str] = None
    attempts: int = 0


_reserve_lock = threading.Lock()
_reserved: set = set()  # 正在寫、但磁碟上可能還看不到的目的地。ponytail: 只管同一個程式內，機器人只會跑一份


def copy_file(src: Path, dest_dir: Path, filename: str) -> Path:
    """
    單次複製：建目的地夾（如不存在）+ copy2，**撞名自動改名，絕不覆蓋**。同步函式。

    ⚠️ 這裡絕對不可以改成「同名直接覆蓋」（規格書 §2、§8、§10、§11.3）。
    `shutil.copy2` 對已存在的目的地是**破壞性寫入**——底層是 `open(dst, 'wb')`，
    開檔當下原檔就歸零。若複製途中網芳斷線（本專案實際遇過 WinError 50，
    見 §4.1），結果會是「原本那張照片沒了、新的那張又不完整」，兩張都救不回來。
    改名另存最壞情況只是多一個 `_(2)` 檔案，由管理員照「待清理清單」刪掉即可
    ——漏存可以補救，覆蓋掉的照片救不回來。
    """
    dest_dir = Path(dest_dir)
    ensure_dir(dest_dir)
    with _reserve_lock:  # 兩個人同時存同名的檔案，不可以都拿到同一個名字（12/27 實測會蓋掉一份）
        dest_path = unique_destination(dest_dir, filename)
        key = os.path.normcase(dest_path)
        _reserved.add(key)
    try:
        if dest_path.name != filename:
            logger.info("目的地已有同名照片 [%s]，另存為 [%s]（絕不覆蓋）", filename, dest_path.name)
        shutil.copy2(src, dest_path)
        return dest_path
    finally:
        with _reserve_lock:
            _reserved.discard(key)


def copy_file_with_retry(
    src: Path,
    dest_dir: Path,
    filename: str,
    retry_times: int = 3,
    retry_delays: Optional[list[float]] = None,
    sleep_fn=time.sleep,
) -> CopyResult:
    """
    單檔重試（規格書 §6.3.2）：寫入失敗自動重試最多 retry_times 次，
    間隔遞增。同步函式，呼叫端需以 asyncio.to_thread() 執行。
    """
    delays = retry_delays if retry_delays is not None else [1, 3, 5]
    last_error: Optional[str] = None
    for attempt in range(1, retry_times + 1):
        try:
            dest_path = copy_file(src, dest_dir, filename)
            return CopyResult(success=True, dest_path=dest_path, attempts=attempt)
        except Exception as exc:  # noqa: BLE001 - 網芳暫時性錯誤種類不定
            last_error = str(exc)
            if attempt < retry_times:
                delay = delays[min(attempt - 1, len(delays) - 1)]
                sleep_fn(delay)
    return CopyResult(success=False, error=last_error, attempts=retry_times)


# ── 刪除圍籬（唯一可刪除的地方：暫存區）──────────────

class TempFenceViolation(PermissionError):
    """嘗試刪除 TEMP_DIR 以外的路徑時擲出。"""


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def safe_delete_in_temp(path: Path, temp_root: Path) -> None:
    """
    刪除暫存區內的檔案或（空/非空）資料夾。
    刪除前一律驗證路徑位於 temp_root 底下，不是就拒絕執行。
    這是全程式唯一具備刪除能力的函式，且僅能作用於暫存區。
    """
    path = Path(path)
    temp_root = Path(temp_root)
    if not _is_within(path, temp_root):
        raise TempFenceViolation(f"拒絕刪除：{path} 不在暫存區 {temp_root} 底下")
    if not path.exists():
        return
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


# ── 機器人 token ─────────────────────────────────────

def read_bot_token(token_file: str, base_dir: Path) -> str:
    """
    從 token 檔讀出機器人 token（V2：token 不寫進 config.py）。
    相對路徑以 base_dir（photo-bot 資料夾）為準。讀不到或格式不對就給看得懂的錯誤。
    """
    path = Path(base_dir) / token_file
    try:
        token = path.read_text(encoding="utf-8-sig").strip()
    except OSError as exc:
        raise SystemExit(f"讀不到機器人 token 檔：{path}（{exc.strerror}）") from None
    if ":" not in token:
        raise SystemExit(f"機器人 token 檔內容不對：{path}（應該是 BotFather 給的 123456:ABC… 那一串）")
    return token


# ── 健檢 ────────────────────────────────────────────

def health_check(dest_dir: Path) -> tuple[bool, Optional[str]]:
    """
    確認目的地資料夾存在而且可寫。回傳 (成功與否, 錯誤訊息)。

    **只看、不寫**（V2）：目的地是 Google Drive 電腦版的資料夾，寫測試檔再刪掉
    會同步成雲端的一次新增＋刪除。也**不建資料夾**：`G:` 沒掛上或路徑打錯時，
    要回報失敗，而不是在錯的地方開一個新的。
    """
    dest_dir = Path(dest_dir)
    try:
        if not dest_dir.is_dir():
            return False, f"找不到資料夾：{dest_dir}（Google Drive 電腦版有開嗎？）"
        if not os.access(dest_dir, os.W_OK):
            return False, f"資料夾不能寫入：{dest_dir}"
        return True, None
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
