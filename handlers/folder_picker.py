"""
選資料夾畫面（V2 規格 §3.1～§3.4）。上傳與「↩️ 這批傳錯了」共用。

- 畫面：全家最近 5 個、🔍 找以前的資料夾、➕ 開新的資料夾、（上傳時）🔄 重新開始。
- 打字一律先比對既有的（方案 A）。新的資料夾、或裡面有子資料夾的舊資料夾，再問照片怎麼放（12/26）：
  放在此資料夾／要建立子資料夾／加到以前資料夾內，三個都是針對「這個資料夾」。
- 聊天室裡永遠只有一個選資料夾畫面有按鈕：換下一步時，前一個留著文字、收掉按鈕、補一行
  「👉 你選了：…」，讓人記得自己點過什麼（12/27）。萬一按鈕沒收成功、還是按到舊的，不算數、
  把目前這一步重發一次。否則舊按鈕的編號會對到新畫面的資料夾，照片無聲無息放錯地方。
- 新建的名稱沒有日期時提醒一句，不強制；子資料夾（例如「第一天」）不問（12/26）。
- 按鈕只帶編號，資料夾路徑存在 context.user_data["picker"]（callback_data 最多 64 bytes）。
  路徑只會來自我們自己的清單（最近資料夾、folders.json），不信任按鈕送來的文字。

選定後交給 upload.py（上傳 → on_folder_chosen；更正 → finish_correction_pick）。
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime

from telegram import Update
from telegram.ext import ContextTypes

import notify
import storage
from folder_search import SEP, day_no, has_date, location_text, match
from keyboards import (
    CB_FP_ADD_DATE,
    CB_FP_BACK,
    CB_FP_CANCEL,
    CB_FP_CREATE,
    CB_FP_ELSEWHERE,
    CB_FP_HERE,
    CB_FP_INTO_OLD,
    CB_FP_NEW,
    CB_FP_NEW_PARENT,
    CB_FP_NO_DATE,
    CB_FP_PARENT_PREFIX,
    CB_FP_PICK_PREFIX,
    CB_FP_SEARCH,
    CB_FP_SUB,
    CB_FP_WITH_SUB,
    add_date_keyboard,
    back_keyboard,
    old_subs_keyboard,
    parent_keyboard,
    picker_keyboard,
    place_keyboard,
    subfolder_keyboard,
    search_none_keyboard,
    search_results_keyboard,
)

logger = logging.getLogger("photo-bot.picker")

PICKER_KEY = "picker"
PICKER_MSG_KEY = "picker_msg"  # 目前這個畫面的訊息編號
PICKER_TEXT_KEY = "picker_text"  # 目前這個畫面的文字，收按鈕時要原樣留著
PICKER_CHOICE_KEY = "picker_choice"  # 在目前這個畫面按了哪一顆
CANCEL_WORDS = {"取消", "返回", "回去", "上一步", "回上一步", "算了", "不要", "不用"}
MODE_UPLOAD = "upload"
MODE_CORRECTION = "correction"
SUBFOLDER_LIST_MAX = 8  # 選好上層後最多列幾個裡面原本的資料夾
_PATH_SPLIT = re.compile(r"[/\\／＼]")  # 「上層/新名稱」的分隔符號（半形、全形都算）


MAX_FOLDER_PATH = 215  # Windows 整條路徑最多 259 個字，留 44 個給檔名和 _(2)


def upload_root(config):
    from handlers import upload
    return upload.drive_root(config)


def folder_label(path: str) -> str:
    """按鈕文字：第 1 層只寫名稱，第 2 層補上在哪個資料夾裡（手機按鈕窄，不寫「在照片裡」）。"""
    parent, _, name = path.rpartition(SEP)
    return f"📥 {name}（在「{parent}」裡）" if parent else f"📥 {name}"


def _state(context: ContextTypes.DEFAULT_TYPE) -> dict:
    return context.user_data.setdefault(PICKER_KEY, {"mode": MODE_UPLOAD, "choices": [], "new_name": None})


def clear(context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop(PICKER_KEY, None)


def current_mode(context: ContextTypes.DEFAULT_TYPE):
    st = context.user_data.get(PICKER_KEY)
    return st["mode"] if st else None


def in_progress(context: ContextTypes.DEFAULT_TYPE) -> bool:
    """已經點過或打過字，不在第一個畫面。這時又有照片進來，不可以把人打回一開始。"""
    return bool((context.user_data.get(PICKER_KEY) or {}).get("moved"))


async def _send(context: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str, reply_markup=None, move: bool = False):
    """
    發出這一步的畫面，並收掉上一個的按鈕。
    move=True 是同一題移到最下面（又有照片進來）：上一個沒選過東西、內容一樣，直接刪掉。
    """
    from handlers import upload  # 區域匯入：upload 也匯入本模組
    st = _state(context)
    st["screen"] = (text, reply_markup)
    sent = await upload._safe_send(context, chat_id, text, reply_markup=reply_markup)
    if sent is not None:
        await close_screen(context, chat_id, delete=move)
        context.user_data[PICKER_MSG_KEY] = sent.message_id
        context.user_data[PICKER_TEXT_KEY] = text
        upload.remember_picker_message(context, chat_id, st["mode"], sent.message_id)
    return sent


async def close_screen(context: ContextTypes.DEFAULT_TYPE, chat_id: int, delete: bool = False, choice=None) -> None:
    """目前這個畫面用完了：文字留著、按鈕收掉，寫上選了什麼。"""
    from handlers import upload
    msg_id = context.user_data.pop(PICKER_MSG_KEY, None)
    text = context.user_data.pop(PICKER_TEXT_KEY, None)
    choice = context.user_data.pop(PICKER_CHOICE_KEY, None) or choice
    if delete or text is None:
        await upload._delete_message_safe(context, chat_id, msg_id)
        return
    await upload.freeze_message(context, chat_id, msg_id, text + (f"\n{notify.user_msg_you_chose(choice)}" if choice else ""))


def _label_of(st: dict, data: str):
    """目前畫面上，帶這個 callback_data 的按鈕寫什麼字。"""
    markup = st["screen"][1]
    return next((b.text for row in markup.inline_keyboard for b in row if b.callback_data == data), None)


async def resend(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    """把目前這一步原封不動移到對話最下面。"""
    text, markup = _state(context)["screen"]
    return await _send(context, chat_id, text, reply_markup=markup, move=True)


def _wrong_folder(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    """「這批傳錯了」要改放的那一批，現在在哪個資料夾。"""
    from handlers import upload
    batch = upload.correction_batch(context, chat_id)
    return batch.folder if batch is not None else None


def _recent_choices(members, limit: int, exclude=None) -> list:
    """
    最近用過的資料夾。同一趟旅行只列最近的那一天，後面接著列旅行本身（要放別天時點它）；
    不然一趟旅行傳個幾天，五個位子就全被「第一天、第二天…」佔滿。
    """
    out = []
    for path in (f["name"] for f in members.family_recent_folders(limit * 4)):
        parent = path.rpartition(SEP)[0]
        if path in out or (parent and parent in out):
            continue
        out += [path, parent] if parent else [path]
    return [p for p in out if p != exclude][:limit]


async def show_picker(context: ContextTypes.DEFAULT_TYPE, chat_id: int, mode: str, header: str, move: bool = False):
    """發出選資料夾的第一個畫面，回傳送出的訊息（失敗為 None）。"""
    members = context.application.bot_data["members"]
    config = context.application.bot_data["config"]
    # 更正時不列剛剛放錯的子資料夾，點了只會被擋下來；放錯的是第 1 層就照列，可能是要改放進它裡面
    wrong = _wrong_folder(context, chat_id) if mode == MODE_CORRECTION else None
    recent = _recent_choices(members, getattr(config, "RECENT_FOLDERS_COUNT", 5),
                             wrong if wrong and SEP in wrong else None)
    context.user_data[PICKER_KEY] = {"mode": mode, "choices": recent, "new_name": None}
    return await _send(
        context, chat_id, header,
        reply_markup=picker_keyboard([folder_label(p) for p in recent], mode == MODE_UPLOAD), move=move,
    )


def parse_new_folder(text: str, folders: list) -> tuple:
    """
    打的字當成新資料夾時的路徑。回傳 (路徑或 None, 錯誤說明或 None, 要拿去搜尋的字)。
    - 「名稱」→ 建在「照片」底下（第 1 層）
    - 「上層/名稱」→ 建在第 1 層資料夾裡（第 2 層，11/08 實測補上）；/、\\、全形／都算
      上層還不存在時兩層一起建（11/08 實測補上），拿上層去搜尋，讓人看得到是不是打錯了既有的名稱
    """
    parts = _PATH_SPLIT.split(text)
    if len(parts) == 1:
        try:
            return storage.validate_folder_name(text), None, text
        except storage.FolderNameError as exc:
            return None, str(exc), text
    parent, child = parts[0].strip(), parts[-1].strip()
    parent_exists = any(f["path"] == parent for f in folders)
    query = child if (child and parent_exists) else parent
    if len(parts) > 2:
        return None, "新資料夾只能建在「照片」底下，或「照片」裡的某個資料夾裡：請打「上層/新名稱」", query
    if not parent:
        return None, "「/」前面要打上層資料夾的名稱", child
    if not child:
        return None, f"要建在「{parent}」裡面的話，請在「/」後面打新資料夾的名稱", query
    try:
        if not parent_exists:
            parent = storage.validate_folder_name(parent)
        return f"{parent}{SEP}{storage.validate_folder_name(child)}", None, query
    except storage.FolderNameError as exc:
        return None, str(exc), query


def new_folder_label(path: str, folders: list = ()) -> str:
    """新建按鈕上的名稱：「金門」、「行程」（在「照片」裡的「金門」裡）、上層也是新的就寫清楚兩個一起建。"""
    name = path.split(SEP)[-1]
    if SEP not in path:
        return f"「{name}」"
    parent = path.split(SEP)[0]
    if not any(f["path"] == parent for f in folders):
        return f"「{parent}」和裡面的「{name}」"
    return f"「{name}」{location_text(path)}"


def _first_level(folders: list) -> list:
    return [f for f in folders if SEP not in f["path"]]


async def _show_parents(context: ContextTypes.DEFAULT_TYPE, chat_id: int, st: dict, paths: list, header: str,
                        new_parent=None):
    st["parents"] = paths
    st["new_parent"] = new_parent
    return await _send(
        context, chat_id, header,
        reply_markup=parent_keyboard([f"📂 {p}" for p in paths], new_parent),
    )


def _exists(context: ContextTypes.DEFAULT_TYPE, path: str) -> bool:
    index = context.application.bot_data.get("folders")
    return index is not None and any(f["path"] == path for f in index.folders)


def _subs_of(context: ContextTypes.DEFAULT_TYPE, parent: str) -> list:
    """parent 裡面原本有的子資料夾路徑，新的在前。"""
    index = context.application.bot_data.get("folders")
    subs = [f for f in (index.folders if index is not None else [])
            if f["path"].startswith(parent + SEP) and f["path"].count(SEP) == 1]
    subs.sort(key=lambda f: f.get("mtime", 0), reverse=True)
    return [f["path"] for f in subs]


async def _ask_place(context: ContextTypes.DEFAULT_TYPE, chat_id: int, st: dict, prefix: str = "") -> None:
    """選好或打好一個第 1 層資料夾：問照片要放在此資料夾、建立子資料夾，還是放進裡面原本有的。"""
    name = st["new_name"]
    is_new, is_day = not _exists(context, name), day_no(name) is not None
    await _send(context, chat_id, prefix + notify.user_msg_place(name, is_new, is_day),
                reply_markup=place_keyboard(is_new, is_day))


async def _create(update: Update, context: ContextTypes.DEFAULT_TYPE, st: dict, path: str) -> None:
    """建 path；第 1 層的名稱沒有日期就先提醒一句，子資料夾不問。"""
    config = context.application.bot_data["config"]
    if len(str(upload_root(config) / path)) > MAX_FOLDER_PATH:
        await _send(context, update.effective_user.id, notify.user_msg_path_too_long(), reply_markup=back_keyboard())
        return
    st["new_name"], st["stage"] = path, None
    if SEP not in path and not has_date(path):
        await _send(context, update.effective_user.id, notify.user_msg_ask_add_date(path),
                    reply_markup=add_date_keyboard())
        return
    await _finish(update, context, st["mode"], path, is_new=True)


async def _start_sub(context: ContextTypes.DEFAULT_TYPE, chat_id: int, st: dict) -> None:
    """選上層：先列出最近用過的資料夾的第 1 層（第 2 層的取它的上層），也可以打字找。"""
    members = context.application.bot_data["members"]
    recent = [f["name"] for f in members.family_recent_folders(10)]
    parents = list(dict.fromkeys(p.split(SEP)[0] for p in recent))[:5]
    st["stage"] = "parent"
    carry = st.get("carry")
    header = (notify.user_msg_into_old_prompt(carry, bool(parents)) if carry
              else notify.user_msg_sub_parent_prompt(bool(parents)))
    await _show_parents(context, chat_id, st, parents, header)


async def _sub_text(update: Update, context: ContextTypes.DEFAULT_TYPE, st: dict, text: str) -> None:
    """建子資料夾流程中打字：選上層時＝找第 1 層資料夾；選好上層後＝新資料夾名稱。"""
    chat_id = update.effective_user.id
    if st["stage"] == "parent":
        index = context.application.bot_data.get("folders")
        found = match(text, _first_level(index.folders)) if index is not None else []
        paths = [f["path"] for f in found]
        # 找不到、或找到的都不是：可以新建這個上層（11/08 實測補上）；打的名稱剛好已存在就不給
        try:
            new_parent = storage.validate_folder_name(text) if text not in paths else None
            name_error = None
        except storage.FolderNameError as exc:
            new_parent, name_error = None, str(exc)
        if not paths:
            header = notify.user_msg_sub_parent_none(text)
        elif st.get("carry"):
            header = notify.user_msg_into_old_prompt(st["carry"], True)
        else:
            header = notify.user_msg_sub_parent_prompt(True)
        if name_error:
            header += "\n" + name_error
        await _show_parents(context, chat_id, st, paths, header, new_parent)
        return
    try:
        if _PATH_SPLIT.search(text):
            raise storage.FolderNameError("這裡只要打新資料夾的名稱，不用打「/」")
        name = storage.validate_folder_name(text)
    except storage.FolderNameError as exc:
        await _send(context, chat_id, str(exc), reply_markup=back_keyboard())
        return
    await _create(update, context, st, f"{st['parent']}{SEP}{name}")


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE, mode: str) -> None:
    """打字＝搜尋（D13 方案 A、D23）；找不到或都不是，再從結果新建。"""
    text = (update.effective_message.text or "").strip()
    st = _state(context)
    st["mode"] = mode
    if text in CANCEL_WORDS:
        await _back(context, update.effective_user.id, mode)
        return
    st["moved"] = True
    opening_new = st.get("stage") == "newname"  # 按過「➕ 開新的資料夾」
    if st.get("stage") and not opening_new:
        await _sub_text(update, context, st, text)
        return
    index = context.application.bot_data.get("folders")
    folders = index.folders if index is not None else []
    new_name, name_error, query = parse_new_folder(text, folders)
    results = index.search(query) if index is not None else []
    st["choices"] = [f["path"] for f in results]
    st["new_name"] = new_name
    chat_id = update.effective_user.id
    new_label = new_folder_label(new_name, folders) if new_name else None
    new_parent = None
    if new_name and SEP in new_name and not any(f["path"] == new_name.split(SEP)[0] for f in folders):
        new_parent = new_name.split(SEP)[0]  # 上層也是新的，提醒一句，看看是不是打錯既有的名稱

    # 不能新建時一定說明原因（11/08 實測：有搜尋結果時原本沒說，看起來像壞掉）
    if results:
        msg = notify.user_msg_new_similar(text) if opening_new else notify.user_msg_search_results()
        if name_error:
            msg += "\n\n⚠️ 不能新建：" + name_error
        if new_parent:
            msg += "\n\n" + notify.user_msg_new_parent_note(new_parent, True)
        await _send(
            context, chat_id, msg,
            reply_markup=search_results_keyboard([folder_label(p) for p in st["choices"]], new_label),
        )
        return
    if new_name and SEP not in new_name:
        await _ask_place(context, chat_id, st, "" if opening_new else notify.user_msg_search_none(query) + "\n\n")
        return
    msg = notify.user_msg_search_none(query)
    if name_error:
        msg += "\n" + name_error
    if new_parent:
        msg += "\n" + notify.user_msg_new_parent_note(new_parent, False)
    await _send(context, chat_id, msg, reply_markup=search_none_keyboard(new_label))


async def _back(context: ContextTypes.DEFAULT_TYPE, chat_id: int, mode: str) -> None:
    from handlers import upload
    clear(context)
    await upload.reshow_picker(context, chat_id, mode)


async def handle_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """所有 fp: 按鈕。"""
    from handlers import upload

    query = update.callback_query
    await upload._safe_answer(query)
    chat_id = update.effective_user.id
    st = context.user_data.get(PICKER_KEY)
    if st is None:  # 剛選好又多按一下 → 不吵；程式重啟過 → 重發畫面；其他 → 說明過期
        await upload.answer_stale_picker(context, chat_id)
        return
    mode = st["mode"]
    if not upload.picker_still_wanted(context, chat_id, mode):
        await upload.answer_stale_picker(context, chat_id)
        return
    if getattr(query.message, "message_id", None) != context.user_data.get(PICKER_MSG_KEY):
        await resend(context, chat_id)  # 按到舊畫面：不照做，把目前這一步移到最下面
        return
    data = query.data
    context.user_data[PICKER_CHOICE_KEY] = _label_of(st, data)
    if data == CB_FP_BACK:
        await _back(context, chat_id, mode)
        return
    if data == CB_FP_CANCEL:
        await upload.cancel_correction(context, chat_id)
        return
    st["moved"] = True

    if data.startswith(CB_FP_PICK_PREFIX):
        try:
            folder = st["choices"][int(data[len(CB_FP_PICK_PREFIX):])]
        except (ValueError, IndexError):
            return
        into_wrong = mode == MODE_CORRECTION and folder == _wrong_folder(context, chat_id)
        if SEP not in folder and (_subs_of(context, folder) or into_wrong):
            st["new_name"], st["stage"] = folder, None
            await _ask_place(context, chat_id, st)
            return
        await _finish(update, context, mode, folder, is_new=False)
    elif data == CB_FP_SEARCH:
        st["stage"] = st["carry"] = None
        await _send(context, chat_id, notify.user_msg_picker_search_prompt(), reply_markup=back_keyboard())
    elif data == CB_FP_NEW:
        st["stage"], st["carry"] = "newname", None
        await _send(context, chat_id, notify.user_msg_picker_new_prompt(), reply_markup=back_keyboard())
    elif data == CB_FP_SUB:
        await _start_sub(context, chat_id, st)
    elif data in (CB_FP_HERE, CB_FP_WITH_SUB, CB_FP_INTO_OLD, CB_FP_ELSEWHERE):
        name = st.get("new_name")
        if not name or SEP in name:
            return  # 舊畫面上的按鈕，名稱已經換成別的了
        if data == CB_FP_ELSEWHERE:
            st["carry"] = name
            await _start_sub(context, chat_id, st)
            return
        st["carry"] = None
        if data == CB_FP_HERE:
            if _exists(context, name):
                await _finish(update, context, mode, name, is_new=False)
            else:
                await _create(update, context, st, name)
            return
        # 兩個都是在「這個資料夾」裡面：接下來打的字就是子資料夾名稱
        st["parent"], st["stage"], st["choices"] = name, "name", []
        if data == CB_FP_WITH_SUB:
            await _send(context, chat_id, notify.user_msg_new_sub_prompt(name), reply_markup=back_keyboard())
            return
        st["choices"] = _subs_of(context, name)[:SUBFOLDER_LIST_MAX]
        if not st["choices"]:
            await _send(context, chat_id, notify.user_msg_no_old_subs(name), reply_markup=back_keyboard())
            return
        await _send(context, chat_id, notify.user_msg_old_subs(name), reply_markup=old_subs_keyboard(
            [f"📥 {p.split(SEP)[-1]}" for p in st["choices"]]))
    elif data == CB_FP_NEW_PARENT:
        parent = st.get("new_parent")
        if not parent:
            return
        if st.get("carry"):  # 名稱前面打過了，兩層一起建
            await _create(update, context, st, f"{parent}{SEP}{st['carry']}")
            return
        st["parent"], st["stage"], st["choices"] = parent, "name", []
        await _send(context, chat_id, notify.user_msg_new_parent_name_prompt(parent), reply_markup=back_keyboard())
    elif data.startswith(CB_FP_PARENT_PREFIX):
        try:
            parent = st.get("parents", [])[int(data[len(CB_FP_PARENT_PREFIX):])]
        except (ValueError, IndexError):
            return
        st["parent"], st["stage"] = parent, "name"
        # 先讓人看到裡面原本有哪些資料夾（新的在前），點了就放進去，避免重複建（11/08 實測）
        subs = _subs_of(context, parent)
        st["choices"] = subs[:SUBFOLDER_LIST_MAX]
        carry = st.get("carry")  # ↪️ 放進別的資料夾裡：名稱前面打過了
        if carry:
            path = f"{parent}{SEP}{carry}"
            if path in subs:
                await _finish(update, context, mode, path, is_new=False)  # 裡面本來就有同名的，直接放進去
                return
            if not subs:
                await _create(update, context, st, path)
                return
            st["new_name"] = path
        await _send(
            context, chat_id,
            notify.user_msg_sub_carry_prompt(parent, carry) if carry
            else notify.user_msg_sub_name_prompt(parent, bool(st["choices"])),
            reply_markup=subfolder_keyboard([f"📥 {p.split(SEP)[-1]}" for p in st["choices"]], carry),
        )
    elif data == CB_FP_CREATE:
        name = st.get("new_name")
        if not name:
            return
        if SEP in name:  # 打了「上層/新名稱」，放哪裡已經說清楚了
            await _create(update, context, st, name)
        else:
            await _ask_place(context, chat_id, st)
    elif data in (CB_FP_ADD_DATE, CB_FP_NO_DATE):
        name = st.get("new_name")
        if not name:
            return
        if data == CB_FP_ADD_DATE:
            name = f"{datetime.now():%Y-%m-%d}{name}"
        await _finish(update, context, mode, name, is_new=True)


async def _finish(update: Update, context: ContextTypes.DEFAULT_TYPE, mode: str, folder: str, is_new: bool) -> None:
    from handlers import upload

    clear(context)
    await close_screen(context, update.effective_user.id)
    if is_new:
        index = context.application.bot_data.get("folders")
        if index is not None:
            try:
                if SEP in folder:  # 上層也可能是新的，一起進清單（add_folder 已存在就略過）
                    await asyncio.to_thread(index.add_folder, folder.split(SEP)[0])
                await asyncio.to_thread(index.add_folder, folder)  # 新建的立刻進清單（§3.3）
            except Exception:  # noqa: BLE001 - 清單寫不進去不影響上傳
                logger.exception("新資料夾寫進 folders.json 失敗")
    if mode == MODE_UPLOAD:
        await upload.on_folder_chosen(context, update.effective_user.id, folder)
    else:
        await upload.finish_correction_pick(update, context, folder)
