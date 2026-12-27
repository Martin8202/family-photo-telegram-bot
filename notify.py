"""
通知管理員（規格書 §9）。所有訊息文字集中於此，方便日後調整措辭。
只給「資料夾 + 張數」，不列出檔名。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from telegram.error import BadRequest, NetworkError, RetryAfter


def _short(text: str, limit: int = 40) -> str:
    """把家人打的字放進回覆時截短：太長會超過 Telegram 一則訊息的上限，整則送不出去。"""
    return text if len(text) <= limit else text[:limit] + "…"


def folder_text(path: str) -> str:
    """資料夾位置：「金門」、「金門」裡的「第一天」（不用反斜線）。"""
    return "裡的".join(f"「{part}」" for part in path.split("\\"))


def msg_upload_success(uploader: str, folder: str, count: int, dest_label: str) -> str:
    return f"✅ {uploader} 上傳成功：{count} 張放進{folder_text(folder)}（{dest_label}）"


def msg_correction(uploader: str, from_folder: str, to_folder: str, moved_count: int, remain_count: int,
                   kept_count: int = 0, failed_count: int = 0) -> str:
    """張數各講各的：轉了幾張、要手動刪幾張、不確定的幾張、沒轉成的幾張。"""
    text = f"↪️ {uploader} 說傳錯了：{moved_count} 張已從{folder_text(from_folder)}複製到{folder_text(to_folder)}"
    if remain_count:
        text += f"\n・舊位置的 {remain_count} 張舊檔要你手動刪，檔名在待清理清單"
    if kept_count:
        text += f"\n・舊位置另外 {kept_count} 張是更早之前就有的，不確定要不要留，沒有列進清單"
    if failed_count:
        text += f"\n🔴 有 {failed_count} 張沒有轉成功，還在舊位置"
    return text


def msg_upload_all_existing(uploader: str, folder: str, count: int) -> str:
    return f"ℹ️ {uploader} 傳的 {count} 張，{folder_text(folder)}裡本來就有了，沒有重複存"


def recovered_line(name: str, folder: str, copied: int, existed: int) -> str:
    where = folder_text(folder)
    if not existed:
        return f"{name}：{copied} 張已補存到{where}"
    if not copied:
        return f"{name}：{existed} 張在{where}裡本來就有了，沒有再多存"
    return f"{name}：{copied + existed} 張都在{where}了（{existed} 張關掉前就存好，這次補存 {copied} 張）"


def msg_members_damaged(kept_as: str, restored) -> str:
    text = f"🔴 成員名單 members.json 壞掉，讀不出來。原檔另存在 data\\{kept_as}\n"
    if restored:
        return text + f"已用 {restored[0]} 的備份還原 {restored[1]} 位成員；那天之後才加入的人要重新註冊"
    return text + "找不到可用的備份，家人會被要求重新註冊。請先不要核准，把正確的 members.json 放回 data 再重開機器人"


def msg_restart_residue(uploader: str, folder: str, count: int) -> str:
    return (f"🔄 {uploader} 傳到一半按了重新開始，{folder_text(folder)}裡已經存了 {count} 張\n"
            "不需要的話請手動刪，檔名在待清理清單")


def msg_write_failure(uploader: str, folder: str, count: int, error: str) -> str:
    return (f"🟠 {uploader} 有 {count} 張暫時存不進{folder_text(folder)}\n原因：{error}\n"
            "照片還在暫存區，沒有不見，最後結果看下一則通知")


def msg_write_still_failed(uploader: str, folder: str, count: int, error: str) -> str:
    return (f"🔴 {uploader} 有 {count} 張重試後還是存不進{folder_text(folder)}\n原因：{error}\n"
            "照片留在暫存區，沒有不見。確認 Google Drive 正常後，重開機器人就會自動補存")


def msg_new_registration(name: str, telegram_id: int) -> str:
    return f"🆕 新成員註冊：{name}（ID: {telegram_id}），請審核"


def msg_unapproved_contact(name: str, telegram_id: int) -> str:
    return f"🔔 已登記未開通者來訊：{name}（ID: {telegram_id}）"


def msg_health_check_failed(dest_label: str, error: str) -> str:
    return f"🔴 {dest_label} 現在不能用\n原因：{error}\n這段時間傳來的照片會先收在暫存區"


def msg_download_failure(uploader: str, folder: str, count: int, error: str) -> str:
    return (
        f"🔴 {uploader} 有 {count} 張從 Telegram 收不下來（要放進：{folder}）\n"
        f"原因：{error}\n"
        f"這批結束時會請對方再傳一次；也可以用 redownload.py 補（已記在 file_index.csv）"
    )


def msg_log_write_failure(what: str, error: str) -> str:
    return (
        f"🔴 寫入「{what}」失敗，這次的紀錄沒有存進去\n"
        f"最可能的原因：你正用 Excel 開著這個檔案，Windows 會鎖住它不讓程式寫入。\n"
        f"請把 Excel 關掉，之後的紀錄就會恢復正常。\n"
        f"（這只影響紀錄，不影響照片；這次漏掉的內容可到 logs/photo-bot.log 查回）\n"
        f"錯誤訊息：{error}"
    )


def msg_prune_failed(error: str) -> str:
    return f"🔴 待清理清單這次沒有整理成功，清單維持原樣，24 小時後會再試\n可能是你正用 Excel 開著它。錯誤訊息：{error}"


def msg_network_blip(error: str) -> str:
    return f"⚪ 網路短暫中斷，已自動重新連線，不用處理\n（{error}）"


def msg_unhandled_error(where: str, error_type: str, error: str) -> str:
    return f"🔴 未預期的程式例外（{where}）\n{error_type}: {error}"


def msg_recovery_report(lines: list[str]) -> str:
    body = "\n".join(lines) if lines else "（無未完成批次）"
    return f"🔁 機器人重新啟動，上次沒存完的照片：\n{body}"


# ── 使用者端訊息（簡單、不揭露背後細節） ────────────

def user_msg_welcome() -> str:
    return "👋 歡迎！第一次使用要先登記一下\n請點下方按鈕開始"


def user_msg_ask_name() -> str:
    return "請告訴我怎麼稱呼你？（例如：媽媽、大姊）\n直接打字告訴我就好"


def user_msg_pending_review() -> str:
    return "已收到登記，等管理員開通後就能使用"


def user_msg_approved() -> str:
    return "🎉 已開通，可以開始用了！"


def user_msg_how_to_start() -> str:
    """
    告訴使用者怎麼開始。V2 只有一種入口：直接傳照片（D17），不用點選單。
    """
    return "要傳照片時，直接把照片傳給我就可以開始了（從相簿或 LINE 分享過來也可以）"


def user_msg_original_quality_tutorial() -> str:
    return (
        "📸 小提醒：手機預設會壓縮照片畫質。\n"
        "想保留原始畫質的話，傳送時請選「以檔案傳送」，"
        "或到 Telegram 設定裡把「照片壓縮」關掉。"
    )


def user_msg_compressed_hint() -> str:
    return "💡 剛剛這張看起來是壓縮過的畫質喔，之後可以試試「以檔案傳送」保留原始畫質。"


def user_msg_not_started() -> str:
    return "直接把照片傳給我就可以上傳喔（從相簿或 LINE 分享過來也可以）"


def user_msg_unsupported_media() -> str:
    return "這種檔案不能傳喔。可以傳照片、影片（mp4、mov），或 PDF、Word、Excel、PowerPoint、txt 文件"


def user_msg_too_large(name: str, size_mb: float, limit_mb: int) -> str:
    return (
        f"「{name}」有 {size_mb:.0f} MB，超過 {limit_mb} MB，機器人收不了 🙏\n"
        "請改用手機的 Google Drive App 上傳，已經通知管理員了"
    )


def msg_too_large_for_admin(uploader: str, name: str, size_mb: float) -> str:
    return f"⚠️ {uploader} 傳了超過上限的檔案「{name}」（{size_mb:.0f} MB），已請對方改用 Drive App"


def user_msg_pending_reminder(count: int) -> str:
    return f"你剛剛傳的 {count} 張還沒選要放哪裡喔"


def user_msg_pending_dropped(count: int) -> str:
    return f"好的，這 {count} 張不存了"


def user_msg_pending_discarded(count: int) -> str:
    return f"你剛剛傳的 {count} 張沒有選資料夾，已經先清掉了；要存的話請再傳一次。"


def msg_pending_discarded_for_admin(uploader: str, count: int) -> str:
    return f"🗑️ {uploader} 傳了 {count} 張但一直沒選資料夾，提醒後也沒回應，暫存已清掉（沒有存進 Google Drive）"


def user_msg_sub_parent_prompt(has_choices: bool) -> str:
    if has_choices:
        return "要建在哪個資料夾裡？點一個，或直接打字找"
    return "要建在哪個資料夾裡？請打資料夾名稱裡的字找"


def user_msg_sub_parent_none(query: str) -> str:
    return f"找不到叫「{_short(query)}」的資料夾。換個字再打一次，或新建一個"


def user_msg_new_parent_note(parent: str, has_results: bool) -> str:
    note = f"💡「照片」裡還沒有「{parent}」，按新建會連它一起建"
    return note + ("。如果是要放進上面既有的資料夾，直接點那一個" if has_results else "")


def user_msg_sub_name_prompt(parent: str, has_subs: bool) -> str:
    if has_subs:
        return (
            f"「{parent}」裡面已經有這些資料夾，要放進其中一個就直接點\n"
            "要建新的，直接打名稱，例如「烤肉」"
        )
    return f"「{parent}」裡面還沒有資料夾。新資料夾要叫什麼？直接打名稱，例如「烤肉」"


def user_msg_sub_carry_prompt(parent: str, name: str) -> str:
    return f"「{parent}」裡面已經有這些資料夾，是同一個就直接點；都不是就新建「{name}」"


def user_msg_new_parent_name_prompt(parent: str) -> str:
    return f"「{parent}」會跟裡面的新資料夾一起建。裡面的新資料夾要叫什麼？直接打名稱，例如「第一天」"


def user_msg_find_prompt() -> str:
    return "要找什麼？打資料夾名稱裡的字或日期，例如「金門」或「7/2」"


def user_msg_find_results() -> str:
    return "找到這些資料夾，點一下看在哪裡："


def user_msg_find_none(query: str) -> str:
    return f"找不到叫「{_short(query)}」的資料夾"


def user_msg_find_location(name: str, where: str) -> str:
    return f"📁 「{name}」{where}\n到 Google Drive App 搜尋「{name}」就找得到"


def msg_cleanup_pruned(removed: int, remaining: int) -> str:
    return f"🧹 待清理清單：拿掉 {removed} 筆已處理的，還剩 {remaining} 筆"


def msg_backup_failed(error: str) -> str:
    return f"🔴 data 每週備份失敗：{error}"


def user_msg_pending_gone() -> str:
    return "這批已經處理過了。要上傳的話，直接把照片傳給我就可以"


def user_msg_error_generic() -> str:
    return "出了點狀況，已通知管理員"


def user_msg_partial_pending(stored: int, failed: int, folder: str) -> str:
    text = f"⚠️ 有 {failed} 張還沒存進{folder_text(folder)}，照片沒有不見，已通知管理員處理，不用再傳一次"
    return text + (f"\n其他 {stored} 張已經存好了" if stored else "")


def user_msg_recovered(ok: int, failed: int, folder: str) -> str:
    text = f"✅ 剛剛機器人中斷了一下，你那 {ok} 張都在{folder_text(folder)}裡了，不用再傳" if ok else "剛剛機器人中斷了一下"
    return text + (f"\n⚠️ 還有 {failed} 張沒存進去，照片沒有不見，已通知管理員" if failed else "")


def user_msg_restart_confirm(count: int) -> str:
    return f"⚠️ 確定要重新開始嗎？\n目前已收到的 {count} 張照片將不會繼續上傳，需要重新傳送。"


def user_msg_restart_done() -> str:
    return "已重新開始。要再傳的話，直接把照片傳給我就可以"


def user_msg_restart_while_saving() -> str:
    return "這批已經在存了（或已經存好），沒辦法中途停下來。存好後如果放錯資料夾，可以按「↩️ 這批傳錯了」"


def user_msg_correction_cancelled(folder: str) -> str:
    return f"好的，不改了，照片還是在{folder_text(folder)}"


def user_msg_correction_picker() -> str:
    return "這批要改放到哪個資料夾？"


def user_msg_correction_same_folder(folder: str) -> str:
    return f"這批本來就在{folder_text(folder)}了，請選另一個資料夾"


def user_msg_correction_done(count: int, new_folder: str, already: int = 0, failed: int = 0) -> str:
    text = f"✅ 已經幫你把這 {count} 張改放到{folder_text(new_folder)}了"
    if already:
        text += f"\n（其中 {already} 張那裡本來就有，沒有重複存）"
    if failed:
        text += f"\n⚠️ 還有 {failed} 張沒有轉成功，留在原本的資料夾，已通知管理員"
    return text


def user_msg_already_corrected() -> str:
    return "這批已經改放過了。還要再改的話，請按最新那則訊息的「↩️ 這批傳錯了」"


def user_msg_batch_expired() -> str:
    """
    「↩️ 這批傳錯了」點下去，但那批的紀錄已經被回收（或程式重啟過）時的說明。

    照片完全沒事，只是程式不再記得「那批是哪些照片」，沒辦法自動搬。
    要講清楚照片沒有不見，否則使用者會嚇到。
    """
    return (
        "這批已經是比較久以前的了，我這邊不再記得它包含哪些照片，沒辦法自動幫你搬。\n"
        "照片都好好的沒有不見喔！需要調整位置的話再跟管理員說一聲。"
    )


def user_msg_correction_processing(new_folder: str) -> str:
    return f"📦 已收到，正在把這批搬到{folder_text(new_folder)}，請稍等…"


def user_msg_correction_progress(progress_bar_text: str) -> str:
    return f"📦 搬移中 {progress_bar_text}"


def user_msg_correction_failed(new_folder: str) -> str:
    return f"⚠️ 搬到{folder_text(new_folder)}的過程出了狀況，已通知管理員處理"


def user_msg_health_check_failed() -> str:
    return "現在暫時無法上傳，請稍後再試"


def user_msg_no_photos_received() -> str:
    return "尚未收到任何照片喔！請先在手機上選擇照片傳送給我，傳完再按此按鈕。"


def user_msg_continue_receiving() -> str:
    return "好的，請繼續傳送照片，傳完後隨時點下方按鈕："


def user_msg_upload_ready(folder: str) -> str:
    return f"✅ 好的，放進{folder_text(folder)}。照片停了就會自動開始上傳，不用再按按鈕"


# ── 選資料夾畫面（V2 §3.1～§3.4）──

def user_msg_picker(count: int) -> str:
    return f"收到 {count} 張！要放進哪個資料夾？"


def user_msg_picker_search_prompt() -> str:
    return (
        "請打資料夾名稱裡的字或日期，例如「金門」或「7/2」"
    )


def user_msg_picker_new_prompt() -> str:
    return "請打新資料夾的名稱，記得加日期，例如「2026-07-02金門之旅」\n要分第一天、第二天的旅行，先打旅行的名稱就好"


def user_msg_place(name: str, is_new: bool, is_day: bool) -> str:
    here = f"📥 照片直接放進「{name}」"
    if not is_new:
        return (f"要放進「{name}」，照片要怎麼放？\n{here}\n"
                "🗂️ 在裡面開一個新的，例如「第三天」\n📂 放進裡面原本有的")
    sub = "🗂️ 在裡面先分一個子資料夾，例如「第一天」"
    if is_day:
        return (f"「{name}」看起來是某趟旅行的其中一天，照片要怎麼放？\n"
                f"↪️ 選是哪一趟旅行，放進那個資料夾裡\n{here}（自己一個資料夾）\n🗂️ 在裡面再分子資料夾，例如「上午」")
    return (f"「{name}」是新的資料夾，照片要怎麼放？\n{here}\n{sub}\n"
            f"↪️ 「{name}」要開在以前的旅行或活動裡面")


def user_msg_you_chose(choice: str) -> str:
    return f"👉 你選了：{choice}"


def user_msg_path_too_long() -> str:
    return "資料夾名稱加起來太長了，電腦存不進去。請把名稱取短一點再打一次"


def user_msg_picker_expired() -> str:
    return "這個畫面已經過期了。要上傳就直接把照片傳給我；要改放位置，請再按一次「↩️ 這批傳錯了」"


def user_msg_new_sub_prompt(parent: str) -> str:
    return f"「{parent}」裡面的新資料夾要叫什麼？直接打名稱，例如「第一天」"


def user_msg_old_subs(parent: str) -> str:
    return f"「{parent}」裡面有這些資料夾，點一個就放進去。都不是的話，直接打新的名稱"


def user_msg_no_old_subs(parent: str) -> str:
    return f"「{parent}」裡面沒有舊資料夾。請直接打名稱新增一個，例如「第一天」"


def user_msg_new_similar(name: str) -> str:
    return f"以前有這些跟「{_short(name)}」相近的資料夾，是同一個的話直接點："


def user_msg_into_old_prompt(name: str, has_choices: bool) -> str:
    how = "點一個，或直接打字找" if has_choices else "請打資料夾名稱裡的字找"
    return f"要把「{name}」放進哪個以前的資料夾？{how}"


def user_msg_search_results() -> str:
    return "找到這些相近的資料夾，要放哪一個？"


def user_msg_search_none(query: str) -> str:
    return f"找不到叫「{_short(query)}」的資料夾"


def user_msg_ask_add_date(name: str) -> str:
    return f"「{name}」裡好像沒有日期，要加嗎？"


def user_msg_already_chosen(folder: str) -> str:
    return f"已經選好{folder_text(folder)}了，照片直接傳就好；要換資料夾請按 🔄 重新開始"


def user_msg_queued_next(count: int, folder: str) -> str:
    return f"上一批存好的時候又收到 {count} 張，一樣放進{folder_text(folder)}，照片停了就會自動上傳"


def user_msg_folder_exists(folder: str, dest_labels: list) -> str:
    """
    使用者打的資料夾名稱已經存在時的說明。

    讓他清楚知道這次是「加進既有相簿」而不是「開一本新的」——不講的話，
    使用者無從分辨，可能以為打錯字開了重複的相簿，或反過來以為開了新的
    結果混進舊照片裡。
    """
    where = "、".join(dest_labels)
    return f"📁 {folder_text(folder)}這個資料夾已經有了（{where}），照片會直接存進去，不會另外開新的"


def user_msg_status(count: int, stored: int = 0, confirming: bool = False) -> str:
    """
    收件階段與確認階段**共用的單一狀態訊息**（規格書 §6.3.1）。

    v3.1 以前分成「📥 收到照片中… X 張」與「⏳ 確認中…（目前共 X 張）」兩則訊息，
    但兩者講的其實是同一件事——「還在收，目前 X 張」——只是使用者按過結束按鈕
    沒有的差別。為此刪一則、發一則，畫面雜訊大於資訊量。合併成一則之後，
    **句尾的狀態標記**就是唯一的差異，也是使用者「我按到了沒」的回饋。

    一併顯示「已存好 N 張」：背景 worker 正同時把照片複製到目的地，讓使用者
    看得到備份進度，緩衝結束後進度條的起跳點才不會顯得突兀（§6.3 設計取捨二）。
    """
    base = f"📥 已收到 {count} 張"
    if stored > 0:
        base += f"（已存好 {stored} 張）"
    if confirming:
        base += "\n⏳ 確認中，稍等一下，我再看看還有沒有照片進來…"
    return base


def user_msg_download_failed_summary(count: int) -> str:
    """下載失敗於本次結束時彙總告知，不逐張打擾使用者（規格書 §8）。"""
    return f"⚠️ 有 {count} 張沒有收到，麻煩再傳一次"


def user_msg_confirming(count: int) -> str:
    """保留給不需要備份張數的呼叫端（例如緩衝期間重複點擊的即時回覆）。"""
    return user_msg_status(count, confirming=True)


def user_msg_uploading(progress_bar_text: str) -> str:
    return f"📤 上傳中 {progress_bar_text}"


def user_msg_done(count: int, folder: str, dest_label: str, skipped_count: int = 0) -> str:
    """
    完成宣告。**在所有決定都做完之後才發出**，故 `count` 已經是最終確定的張數。

    `count` 是這次**實際存進相簿**的張數——必須跟相簿裡真正多出來的張數對得上，
    否則就是在騙人（使用者實測時「傳 15 張但相簿裡其實只有 6 張不同」的困惑
    正是這樣來的）。`skipped_count` 是使用者選擇「不用存」的重複張數，一併交代
    才不會讓他以為漏傳。
    """
    base = f"✅ 完成！{count} 張 → {folder_text(folder)}（{dest_label}）"
    if skipped_count > 0:
        base += f"\n（另有 {skipped_count} 張相簿裡已經有了，依你的選擇沒有重複存）"
    return base


def user_msg_duplicate_gone() -> str:
    return "這題已經過期了。重複的照片沒有再多存一份，資料夾裡本來就有"


def user_msg_all_existing(count: int, folder: str) -> str:
    return f"👌 這 {count} 張{folder_text(folder)}裡本來就有了，沒有重複存"


def user_msg_duplicate_ask(count: int, folder: str) -> str:
    return (
        f"💡 這次有 {count} 張，{folder_text(folder)}裡已經有一模一樣的了。\n"
        f"還要再存一份嗎？"
    )


def user_msg_duplicate_copying(count: int, folder: str) -> str:
    """按下「還是存一份」的即時回覆。複製可能要跑一陣子，先讓使用者知道有收到。"""
    return f"好的，正在把這 {count} 張也存進{folder_text(folder)}…"


def user_msg_duplicate_copied(count: int, folder: str) -> str:
    return f"✅ 好的，這 {count} 張也存進{folder_text(folder)}了"


def user_msg_duplicate_skipped(count: int) -> str:
    return f"👍 好的，這 {count} 張就不重複存了（相簿裡原本那份完全沒動）"


def msg_duplicates_for_admin(uploader: str, folder: str, count: int) -> str:
    return (
        f"ℹ️ {uploader} 選了「還是存一份」：{folder_text(folder)}裡有 {count} 張現在各有兩份\n"
        f"多存的那份列在待清理清單，不需要的話可以刪"
    )


def user_msg_cloud_note() -> str:
    return "☁️ 幾分鐘後在 Google Drive 上看得到"


async def send_with_retry(send, tries: int = 3):
    """
    送一則訊息，網路斷線、Telegram 太忙時等一下再送。最後還是不行就丟出原本的例外。

    原本送失敗就算了：「有 1 張沒收到，請再傳一次」剛好遇到斷線，就沒有人知道少了一張（12/27 實測）。
    斷線時分不出對方收到沒，偶爾會重複一則，比漏掉好。
    """
    for attempt in range(1, tries + 1):
        try:
            return await send()
        except BadRequest:
            raise  # 內容有錯，再送幾次都一樣（BadRequest 是 NetworkError 的子類別，要先攔）
        except (NetworkError, RetryAfter) as exc:
            if attempt == tries:
                raise
            wait = getattr(exc, "retry_after", attempt)
            await asyncio.sleep(min(wait.total_seconds() if hasattr(wait, "total_seconds") else wait, 10))


class Notifier:
    """
    實際發送 Telegram 訊息的薄封裝（依賴 telegram.Bot，交由呼叫端注入）。

    通知失敗（例如管理員／使用者尚未對 bot 按過 START，Telegram 回
    "Chat not found"）絕不可讓呼叫端的核心流程（健檢、上傳、復原…）
    整個崩潰，因此這裡一律吞下例外並記錄 log，而非往外拋。
    """

    def __init__(self, bot, admin_id: int):
        self._bot = bot
        self._admin_id = admin_id
        self._logger = logging.getLogger("photo-bot.notify")

    async def _send(self, chat_id: int, text: str, reply_markup=None) -> bool:
        try:
            await send_with_retry(
                lambda: self._bot.send_message(chat_id=chat_id, text=text, reply_markup=reply_markup)
            )
            return True
        except Exception as exc:  # noqa: BLE001 - 通知失敗不可中斷主流程
            self._logger.error("發送 Telegram 訊息失敗（chat_id=%s）：%s", chat_id, exc)
            return False

    async def notify_admin(self, text: str, reply_markup=None) -> bool:
        return await self._send(self._admin_id, text, reply_markup)

    async def notify_user(self, telegram_id: int, text: str, reply_markup=None) -> bool:
        return await self._send(telegram_id, text, reply_markup)
