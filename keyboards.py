"""集中管理所有 Telegram inline / reply 按鈕，避免文字散落各處難以維護。"""

from __future__ import annotations

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardRemove,
)

CB_REGISTER = "register"
CB_APPROVE_PREFIX = "approve:"
CB_REJECT_PREFIX = "reject:"
CB_START_UPLOAD = "start_upload"
CB_RESTART = "restart"
CB_RESTART_CONFIRM = "restart_confirm"
CB_RESTART_CANCEL = "restart_cancel"
CB_FINISH = "finish"
CB_CONTINUE_RECEIVING = "continue_receiving"
CB_CORRECTION = "correction"
CB_UPLOAD_AGAIN = "upload_again"
CB_DUP_COPY = "dup_copy"
CB_DUP_SKIP = "dup_skip"
CB_FIND_PREFIX = "find:"        # 找東西的按鈕（只回位置文字，不上傳）
CB_FIND_PICK_PREFIX = "find:pick:"
CB_FIND_RETYPE = "find:retype"
CB_PENDING_KEEP = "pend:keep"
CB_PENDING_DROP = "pend:drop"
# 選資料夾畫面（handlers/folder_picker.py）。資料夾一律用編號（fp:pick:3），名稱存在
# context.user_data：Telegram 的 callback_data 最多 64 bytes，第 2 層中文路徑放不下。
CB_FP_PREFIX = "fp:"
CB_FP_PICK_PREFIX = "fp:pick:"
CB_FP_SEARCH = "fp:search"
CB_FP_NEW = "fp:new"
CB_FP_CREATE = "fp:create"
CB_FP_ADD_DATE = "fp:adddate"
CB_FP_NO_DATE = "fp:nodate"
CB_FP_SUB = "fp:sub"                 # ↩️ 換別的資料夾
CB_FP_PARENT_PREFIX = "fp:parent:"   # 選了上層資料夾（帶編號）
CB_FP_NEW_PARENT = "fp:newparent"    # 上層也是新的
CB_FP_HERE = "fp:here"               # 開新資料夾：照片放在此資料夾
CB_FP_WITH_SUB = "fp:withsub"        # 開新資料夾：要建立子資料夾
CB_FP_INTO_OLD = "fp:intoold"        # 加到以前資料夾內：這個資料夾裡面原本有的子資料夾
CB_FP_CANCEL = "fp:cancel"           # 「這批傳錯了」按錯了，不改了
CB_FP_BACK = "fp:back"               # 回到選資料夾的第一個畫面
CB_FP_ELSEWHERE = "fp:elsewhere"     # 把剛打的新資料夾開在別的資料夾裡


def register_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("📝 我要註冊", callback_data=CB_REGISTER)]])


def approve_reject_keyboard(telegram_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ 開通", callback_data=f"{CB_APPROVE_PREFIX}{telegram_id}"),
        InlineKeyboardButton("❌ 拒絕", callback_data=f"{CB_REJECT_PREFIX}{telegram_id}"),
    ]])


def clear_persistent_keyboard() -> ReplyKeyboardRemove:
    """
    清除輸入框下方的常駐按鈕（v3.12）。

    上傳功能已移進 Telegram 的 ☰ 指令選單（見規格書 §6.1），常駐按鈕變成多餘——
    而且它在使用者開始打字時會被 Telegram 用戶端自動收起來，本來就不是可靠的入口。

    ⚠️ 必須**主動送出這個移除指令**：Telegram 的常駐鍵盤是「每個對話的持續狀態」，
    只是不再附上新的鍵盤並不會讓舊的消失——已經看得到按鈕的使用者會一直看得到。
    """
    return ReplyKeyboardRemove()


def picker_keyboard(labels: list[str], with_restart_button: bool) -> InlineKeyboardMarkup:
    """
    選資料夾畫面（V2 §3.1）：最近 5 個 → 🔍 找以前的 → ➕ 開新的 →（上傳時）🔄 重新開始。
    11/08 曾拿掉「➕ 新的資料夾」（按了還是變成搜尋，重複）；12/26 加回來：第一次傳一趟旅行的人
    想的是「開新的」，不會去點「建在某個資料夾裡」。現在按了會再問照片怎麼放（new_place_keyboard）。
    """
    rows = [[InlineKeyboardButton(label, callback_data=f"{CB_FP_PICK_PREFIX}{i}")] for i, label in enumerate(labels)]
    rows.append([InlineKeyboardButton("🔍 找以前的資料夾", callback_data=CB_FP_SEARCH)])
    rows.append([InlineKeyboardButton("➕ 開新的資料夾", callback_data=CB_FP_NEW)])
    if with_restart_button:
        rows.append(restart_row())
    else:  # 更正：按錯「這批傳錯了」要有路可以走，不然接著打的字會被當成要改放的地方
        rows.append([InlineKeyboardButton("❌ 不改了", callback_data=CB_FP_CANCEL)])
    return InlineKeyboardMarkup(rows)


def back_row() -> list:
    """
    第一個畫面以外的每一步都有這顆（12/26 扮演家人實測：點錯了沒有路可以回頭）。
    🔄 重新開始只留在第一個畫面：它會丟掉整批照片，放在這裡容易被當成「回上一步」。
    """
    return [InlineKeyboardButton("↩️ 回到一開始", callback_data=CB_FP_BACK)]


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([back_row()])


def _pick_rows(labels: list[str]) -> list:
    return [[InlineKeyboardButton(label, callback_data=f"{CB_FP_PICK_PREFIX}{i}")] for i, label in enumerate(labels)]


def search_results_keyboard(labels: list[str], new_label) -> InlineKeyboardMarkup:
    """
    搜尋結果（V2 §3.3）：相近資料夾，再來是「➕ 都不是，新建」（名稱不合規則時不給）。
    new_label 是帶引號的顯示文字，例如「金門」或「行程」（在「照片」裡的「金門」裡）。
    """
    rows = _pick_rows(labels)
    if new_label:
        rows.append([InlineKeyboardButton(f"➕ 都不是，新建{new_label}", callback_data=CB_FP_CREATE)])
    return InlineKeyboardMarkup(rows + [back_row()])


def search_none_keyboard(new_label) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(f"✅ 新建{new_label}", callback_data=CB_FP_CREATE)]] if new_label else []
    return InlineKeyboardMarkup(rows + [back_row()])


def place_keyboard(is_new: bool, is_day: bool) -> InlineKeyboardMarkup:
    """
    選好或打好一個資料夾後：照片要怎麼放，都是三個選項（12/26 使用者定）。
    新的裡面一定還沒有東西，所以第三個給「↪️ 放進別的資料夾裡」；
    以前的才給「📂 加到以前資料夾內」。名稱像「第五天」時，放進旅行裡排第一個。
    """
    here = [InlineKeyboardButton("📥 放在此資料夾", callback_data=CB_FP_HERE)]
    sub = [InlineKeyboardButton("🗂️ 要建立子資料夾", callback_data=CB_FP_WITH_SUB)]
    old = [InlineKeyboardButton("📂 加到以前資料夾內", callback_data=CB_FP_INTO_OLD)]
    elsewhere = [InlineKeyboardButton("↪️ 放進別的資料夾裡", callback_data=CB_FP_ELSEWHERE)]
    if not is_new:
        rows = [here, sub, old]
    elif is_day:
        rows = [elsewhere, here, sub]
    else:
        rows = [here, sub, elsewhere]
    return InlineKeyboardMarkup(rows + [back_row()])


def parent_keyboard(labels: list[str], new_parent=None) -> InlineKeyboardMarkup:
    """「↪️ 放進別的資料夾裡」：選要放進哪個（只有第 1 層）；打的名稱不存在時可以新建。"""
    rows = [[InlineKeyboardButton(label, callback_data=f"{CB_FP_PARENT_PREFIX}{i}")] for i, label in enumerate(labels)]
    if new_parent:
        rows.append([InlineKeyboardButton(f"➕ 新建「{new_parent}」再放進去", callback_data=CB_FP_NEW_PARENT)])
    return InlineKeyboardMarkup(rows + [back_row()])


def old_subs_keyboard(labels: list[str]) -> InlineKeyboardMarkup:
    """「📂 加到以前資料夾內」：這個資料夾裡面原本有的子資料夾，點了就放進去。"""
    return InlineKeyboardMarkup(
        _pick_rows(labels) + [[InlineKeyboardButton("↩️ 回上一步", callback_data=CB_FP_CREATE)]])


def subfolder_keyboard(labels: list[str], new_name=None) -> InlineKeyboardMarkup:
    """選好要放進哪個資料夾後：裡面已經有的（點了就放進去）＋換別的。前面打過名稱的給新建按鈕。"""
    rows = _pick_rows(labels)
    if new_name:
        rows.append([InlineKeyboardButton(f"➕ 都不是，新建「{new_name}」", callback_data=CB_FP_CREATE)])
    rows.append([InlineKeyboardButton("↩️ 換別的資料夾", callback_data=CB_FP_SUB)])
    return InlineKeyboardMarkup(rows + [back_row()])


def add_date_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("📅 加今天的日期", callback_data=CB_FP_ADD_DATE),
        InlineKeyboardButton("不用", callback_data=CB_FP_NO_DATE),
    ], back_row()])


def in_session_keyboard(show_finish: bool = False) -> InlineKeyboardMarkup:
    rows = []
    if show_finish:
        rows.append([InlineKeyboardButton("⚡ 沒照片了，發送並寫入", callback_data=CB_FINISH)])
        rows.append([InlineKeyboardButton("📷 我還有照片沒傳完", callback_data=CB_CONTINUE_RECEIVING)])
    rows.append([InlineKeyboardButton("🔄 重新開始", callback_data=CB_RESTART)])
    return InlineKeyboardMarkup(rows)


def restart_row() -> list:
    return [InlineKeyboardButton("🔄 重新開始", callback_data=CB_RESTART)]


def restart_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ 確定重來", callback_data=CB_RESTART_CONFIRM),
        InlineKeyboardButton("❌ 取消，繼續原本的", callback_data=CB_RESTART_CANCEL),
    ]])


def duplicate_decision_keyboard() -> InlineKeyboardMarkup:
    """偵測到重複照片時，問使用者要不要還是存一份（§10）。"""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ 要，還是存一份", callback_data=CB_DUP_COPY)],
        [InlineKeyboardButton("❌ 不用了，跳過", callback_data=CB_DUP_SKIP)],
    ])


def find_results_keyboard(labels: list[str]) -> InlineKeyboardMarkup:
    """找東西的結果（V2 §3.5）：按鈕是 🔗，跟上傳時的 📥 明顯不同。"""
    rows = [[InlineKeyboardButton(label, callback_data=f"{CB_FIND_PICK_PREFIX}{i}")] for i, label in enumerate(labels)]
    rows.append([InlineKeyboardButton("✏️ 重打", callback_data=CB_FIND_RETYPE)])
    return InlineKeyboardMarkup(rows)


def find_none_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("✏️ 重打", callback_data=CB_FIND_RETYPE)]])


def pending_reminder_keyboard() -> InlineKeyboardMarkup:
    """沒選資料夾的提醒（V2 §3.7）。"""
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("📥 還要上傳", callback_data=CB_PENDING_KEEP),
        InlineKeyboardButton("❌ 不用存", callback_data=CB_PENDING_DROP),
    ]])


def correction_keyboard() -> InlineKeyboardMarkup:
    """
    上傳完成後的按鈕列。V2 拿掉「📷 再傳一批」：直接傳照片就會開新的一批（D17）。
    CB_UPLOAD_AGAIN 仍保留，舊訊息上的按鈕被點到時回一句提示。
    """
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("↩️ 這批傳錯了", callback_data=CB_CORRECTION),
    ]])
