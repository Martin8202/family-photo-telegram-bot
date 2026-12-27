"""V2 階段 2a：單一入口、選資料夾畫面、搜尋與新建、自動上傳、上傳中又傳照片（D17、D23、D24）。"""

from datetime import datetime

import pytest

from folder_search import FolderIndex
from handlers import upload

from test_antigravity_e2e_suite import (  # noqa: F401 - env 是 fixture，靠 import 帶進來
    DummyContext,
    DummyMessage,
    DummyUpdate,
    DummyUser,
    _open_session,
    _press,
    _send_photo,
    ctx_with_job,
    env,
)


def _approve(app, user):
    members = app.bot_data["members"]
    members.register(user.id, user.first_name)
    members.approve(user.id)


def _texts(app, chat_id):
    return [m["text"] for m in app.bot.sent_messages if m["chat_id"] == chat_id]


@pytest.mark.asyncio
async def test_picker_waits_then_reanchors_when_more_photos_arrive(env):
    app, *_ = env
    ctx = DummyContext(app)
    user = DummyUser(2001, "媽媽")
    _approve(app, user)

    for i in range(3):
        await _send_photo(app, ctx, user, f"p{i}", 10 + i)
    assert not any("收到" in t for t in _texts(app, 2001)), "照片還在進來時不跳畫面"
    assert app.job_queue.get_jobs_by_name("picker:2001"), "排好 3 秒後的畫面"

    await upload._picker_fire(ctx_with_job(ctx, 2001))
    session = app.bot_data["sessions"].get(2001)
    first_id = session.picker_message_id
    assert _texts(app, 2001)[-1] == "收到 3 張！要放進哪個資料夾？"

    for i in range(3, 5):
        await _send_photo(app, ctx, user, f"p{i}", 10 + i)
    await upload._picker_fire(ctx_with_job(ctx, 2001))
    assert (2001, first_id) in app.bot.deleted_messages, "舊畫面要刪掉、新的發在最下面"
    assert _texts(app, 2001)[-1] == "收到 5 張！要放進哪個資料夾？"

    n = len(app.bot.sent_messages)
    await upload._picker_fire(ctx_with_job(ctx, 2001))
    assert len(app.bot.sent_messages) == n, "張數沒變就不重發"
    await session.pipeline.drain()


@pytest.mark.asyncio
async def test_search_picks_second_level_folder_and_uploads_there(env):
    app, data_dir, _, nas_dir, _ = env
    (nas_dir / "家人" / "2026-07-02金門泉州之旅").mkdir(parents=True)
    index = FolderIndex(data_dir / "folders.json", nas_dir)
    index.rescan()
    app.bot_data["folders"] = index
    ctx = DummyContext(app)
    user = DummyUser(2002, "爸爸")
    _approve(app, user)

    await _send_photo(app, ctx, user, "km1", 10)
    await upload.handle_folder_text(DummyUpdate(user, DummyMessage(11, "0702金門", 2002, app.bot)), ctx)
    markup = app.bot.sent_messages[-1]["reply_markup"]
    buttons = [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]
    assert buttons[0] == ("📥 2026-07-02金門泉州之旅（在「家人」裡）", "fp:pick:0")
    assert all(len(cb.encode()) <= 64 for _, cb in buttons), "callback_data 不可超過 64 bytes"
    assert any(cb == "fp:create" for _, cb in buttons), "最後一顆是「都不是，新建」"

    await _press(app, ctx, user, "fp:pick:0")
    session = app.bot_data["sessions"].get(2002)
    assert session.folder == "家人\\2026-07-02金門泉州之旅"
    await session.pipeline.settle()
    await upload._debounce_fire(ctx_with_job(ctx, 2002))
    assert len(list((nas_dir / "家人" / "2026-07-02金門泉州之旅").glob("*.jpg"))) == 1
    assert index.dirty, "上傳完成後標記要重掃（等全家閒置 10 分鐘）"


@pytest.mark.asyncio
async def test_new_folder_without_date_offers_today(env):
    app, data_dir, _, nas_dir, _ = env
    index = FolderIndex(data_dir / "folders.json", nas_dir)
    index.load()
    app.bot_data["folders"] = index
    ctx = DummyContext(app)
    user = DummyUser(2003, "阿姨")
    _approve(app, user)

    await _send_photo(app, ctx, user, "bbq1", 10)
    await upload.handle_folder_text(DummyUpdate(user, DummyMessage(11, "烤肉", 2003, app.bot)), ctx)
    assert "找不到叫「烤肉」的資料夾" in _texts(app, 2003)[-1]
    await _press(app, ctx, user, "fp:here")
    assert "好像沒有日期" in _texts(app, 2003)[-1]
    await _press(app, ctx, user, "fp:adddate")

    expected = f"{datetime.now():%Y-%m-%d}烤肉"
    assert app.bot_data["sessions"].get(2003).folder == expected
    assert any(f["path"] == expected for f in index.folders), "新建的立刻進資料夾清單"
    await app.bot_data["sessions"].get(2003).pipeline.drain()


@pytest.mark.asyncio
async def test_picker_separates_old_and_new(env):
    """12/26：第一個畫面分成「找以前的」和「開新的」，不再出現「建在某個資料夾裡」。"""
    app, *_ = env
    ctx = DummyContext(app)
    user = DummyUser(2005, "妹妹")
    _approve(app, user)
    await _send_photo(app, ctx, user, "n1", 10)
    await upload._picker_fire(ctx_with_job(ctx, 2005))
    labels = [b.text for row in app.bot.sent_messages[-1]["reply_markup"].inline_keyboard for b in row]
    assert labels == ["🔍 找以前的資料夾", "➕ 開新的資料夾", "🔄 重新開始"]
    await app.bot_data["sessions"].get(2005).pipeline.drain()


@pytest.mark.asyncio
async def test_create_inside_existing_first_level_folder(env):
    """11/08 實測：打「上層/新名稱」可以建在第 2 層；子資料夾不問日期（12/26）。"""
    app, data_dir, _, nas_dir, _ = env
    (nas_dir / "測試").mkdir()
    index = FolderIndex(data_dir / "folders.json", nas_dir)
    index.rescan()
    app.bot_data["folders"] = index
    ctx = DummyContext(app)
    user = DummyUser(2006, "弟弟")
    _approve(app, user)
    await _send_photo(app, ctx, user, "sub1", 10)

    await upload.handle_folder_text(DummyUpdate(user, DummyMessage(11, "測試／烤肉", 2006, app.bot)), ctx)
    labels = [b.text for row in app.bot.sent_messages[-1]["reply_markup"].inline_keyboard for b in row]
    assert any("新建「烤肉」（在「照片」裡的「測試」裡）" in t for t in labels)
    await _press(app, ctx, user, "fp:create")

    session = app.bot_data["sessions"].get(2006)
    assert session.folder == "測試\\烤肉"
    assert not any("好像沒有日期" in t for t in _texts(app, 2006))
    await session.pipeline.settle()
    await upload._debounce_fire(ctx_with_job(ctx, 2006))
    assert len(list((nas_dir / "測試" / "烤肉").glob("*.jpg"))) == 1


@pytest.mark.asyncio
async def test_restart_while_saving_is_refused(env):
    """11/08 實測：寫入中按重新開始，同一批會同時「完成」又被列成中止殘留。已經在存就不中止。"""
    from test_antigravity_e2e_suite import DummyCallbackQuery

    app, *_ = env
    ctx = DummyContext(app)
    user = DummyUser(2010, "阿公")
    session = await _open_session(app, ctx, user, "2026-11-08存檔中")
    await _send_photo(app, ctx, user, "s1", 10)
    await session.pipeline.settle()
    session.stage = "processing"  # 模擬正在寫入

    async def press(handler, data):
        m = DummyMessage(30, "", 2010, app.bot)
        await handler(DummyUpdate(user, m, DummyCallbackQuery(data, user, m)), ctx)

    await press(upload.handle_restart_button, "restart")
    assert "這批已經在存了" in app.bot.sent_messages[-1]["text"]
    assert session.stage == "processing", "不可以把寫入中的批次改成等確認"

    # 確認畫面早就出現、現在才按「確定重來」：一樣不中止、不列殘留
    await press(upload.handle_restart_confirm, "restart_confirm")
    assert "這批已經在存了" in app.bot.sent_messages[-1]["text"]
    assert app.bot_data["sessions"].get(2010) is session and session.temp_dir.exists()
    assert not app.bot_data["logs"].cleanup_list.read_all_rows()
    await session.pipeline.drain()


@pytest.mark.asyncio
async def test_correction_to_same_folder_is_refused(env):
    """11/08 實測：「這批傳錯了」選到原本的資料夾，原本會在同一處多一份 _(2) 並把原檔列進待清理清單。"""
    from state import CompletedBatch
    from test_antigravity_e2e_suite import DummyCallbackQuery

    app, _, _, nas_dir, _ = env
    ctx = DummyContext(app)
    user = DummyUser(2009, "舅舅")
    _approve(app, user)
    folder = nas_dir / "2026-11-08測試"
    folder.mkdir()
    photo = folder / "20261108_105925_a1905e49.jpg"
    photo.write_bytes(b"x")
    app.bot_data["members"].push_recent_folder(2009, "2026-11-08測試", None, 5)
    app.bot_data["sessions"].set_last_batch(CompletedBatch(
        telegram_id=2009, folder="2026-11-08測試", destination_label="Google Drive", files=[],
        written_paths={"Google Drive": [("fid", photo)]}, completed_at=datetime.now(),
    ))
    m = DummyMessage(20, "", 2009, app.bot)
    await upload.handle_correction_button(DummyUpdate(user, m, DummyCallbackQuery("correction", user, m)), ctx)
    await upload.handle_folder_text(DummyUpdate(user, DummyMessage(21, "2026-11-08測試", 2009, app.bot)), ctx)
    await _press(app, ctx, user, "fp:here")  # 還是打了原本的資料夾

    assert app.bot.sent_messages[-1]["text"] == "這批本來就在「2026-11-08測試」了，請選另一個資料夾"
    assert sorted(p.name for p in folder.iterdir()) == [photo.name], "不可以在原資料夾多複製一份"
    assert not app.bot_data["logs"].cleanup_list.read_all_rows()
    assert ctx.user_data.get(upload.AWAITING_CORRECTION_FLAG) is True, "還可以接著選別的資料夾"


@pytest.mark.asyncio
async def test_sub_folder_button_flow(env):
    """📂 建在某個資料夾裡：選上層（最近用過的取第 1 層／打字找）→ 打名稱 → 建在第 2 層（不問日期）。"""
    app, data_dir, _, nas_dir, _ = env
    (nas_dir / "家人" / "2026-07-02金門").mkdir(parents=True)
    (nas_dir / "旅行").mkdir()
    index = FolderIndex(data_dir / "folders.json", nas_dir)
    index.rescan()
    app.bot_data["folders"] = index
    ctx = DummyContext(app)
    user = DummyUser(2008, "姑姑")
    _approve(app, user)
    app.bot_data["members"].push_recent_folder(2008, "家人\\2026-07-02金門", None, 5)
    await _send_photo(app, ctx, user, "s1", 10)
    await upload._picker_fire(ctx_with_job(ctx, 2008))

    await _press(app, ctx, user, "fp:sub")
    labels = [b.text for row in app.bot.sent_messages[-1]["reply_markup"].inline_keyboard for b in row]
    assert labels[0] == "📂 家人", "最近用過的第 2 層資料夾，列出它的上層"

    # 選了上層：先看到裡面原本有哪些資料夾，點了就放進去；也能換一個上層（11/08 實測）
    await _press(app, ctx, user, "fp:parent:0")
    sent = app.bot.sent_messages[-1]
    assert "「家人」裡面已經有這些資料夾" in sent["text"]
    labels = [b.text for row in sent["reply_markup"].inline_keyboard for b in row]
    assert labels[:2] == ["📥 2026-07-02金門", "↩️ 換別的資料夾"]
    await _press(app, ctx, user, "fp:sub")

    # 也可以打字找上層；只列第 1 層
    await upload.handle_folder_text(DummyUpdate(user, DummyMessage(11, "旅行", 2008, app.bot)), ctx)
    labels = [b.text for row in app.bot.sent_messages[-1]["reply_markup"].inline_keyboard for b in row]
    assert labels[0] == "📂 旅行"
    await _press(app, ctx, user, "fp:parent:0")
    assert "「旅行」裡面還沒有資料夾" in app.bot.sent_messages[-1]["text"]

    await upload.handle_folder_text(DummyUpdate(user, DummyMessage(12, "a/b", 2008, app.bot)), ctx)
    assert "不用打「/」" in app.bot.sent_messages[-1]["text"], "名稱不合規則就說原因，留在這一步"
    await upload.handle_folder_text(DummyUpdate(user, DummyMessage(13, "宜蘭", 2008, app.bot)), ctx)

    session = app.bot_data["sessions"].get(2008)
    assert session.folder == "旅行\\宜蘭"
    await session.pipeline.settle()
    await upload._debounce_fire(ctx_with_job(ctx, 2008))
    assert len(list((nas_dir / "旅行" / "宜蘭").glob("*.jpg"))) == 1


@pytest.mark.asyncio
async def test_create_new_parent_and_child_together(env):
    """11/08 實測：上層還不存在時，打字或用 📂 都可以兩層一起建；會提醒上層是新的。"""
    app, data_dir, _, nas_dir, _ = env
    (nas_dir / "測試").mkdir()
    index = FolderIndex(data_dir / "folders.json", nas_dir)
    index.rescan()
    app.bot_data["folders"] = index
    ctx = DummyContext(app)
    user = DummyUser(2011, "阿嬤")
    _approve(app, user)

    # 打字：「新旅行/第一天」
    await _send_photo(app, ctx, user, "np1", 10)
    await upload.handle_folder_text(DummyUpdate(user, DummyMessage(11, "2026-12-01新旅行/第一天", 2011, app.bot)), ctx)
    sent = app.bot.sent_messages[-1]
    assert "還沒有「2026-12-01新旅行」，按新建會連它一起建" in sent["text"]
    labels = [b.text for row in sent["reply_markup"].inline_keyboard for b in row]
    assert "✅ 新建「2026-12-01新旅行」和裡面的「第一天」" in labels
    await _press(app, ctx, user, "fp:create")
    session = app.bot_data["sessions"].get(2011)
    assert session.folder == "2026-12-01新旅行\\第一天"
    assert any(f["path"] == "2026-12-01新旅行" for f in index.folders), "新上層也進資料夾清單"
    await session.pipeline.settle()
    await upload._debounce_fire(ctx_with_job(ctx, 2011))
    assert len(list((nas_dir / "2026-12-01新旅行" / "第一天").glob("*.jpg"))) == 1

    # 📂：打一個不存在的上層 →「➕ 新建上層」→ 打名稱
    await _send_photo(app, ctx, user, "np2", 20)
    await upload._picker_fire(ctx_with_job(ctx, 2011))
    await _press(app, ctx, user, "fp:sub")
    await upload.handle_folder_text(DummyUpdate(user, DummyMessage(21, "2026-12-24聖誕", 2011, app.bot)), ctx)
    labels = [b.text for row in app.bot.sent_messages[-1]["reply_markup"].inline_keyboard for b in row]
    assert "➕ 新建「2026-12-24聖誕」再放進去" in labels
    await _press(app, ctx, user, "fp:newparent")
    assert "會跟裡面的新資料夾一起建" in app.bot.sent_messages[-1]["text"]
    await upload.handle_folder_text(DummyUpdate(user, DummyMessage(22, "2026-12-24交換禮物", 2011, app.bot)), ctx)
    session = app.bot_data["sessions"].get(2011)
    assert session.folder == "2026-12-24聖誕\\2026-12-24交換禮物"
    await session.pipeline.drain()


@pytest.mark.asyncio
@pytest.mark.parametrize("text, reason", [
    ("測試/", "「/」後面打新資料夾的名稱"),
    ("/烤肉", "「/」前面要打上層資料夾的名稱"),
    ("壞?上層/烤肉", "不能有這些符號"),
    ("測試/a/b", "請打「上層/新名稱」"),
    ("測試?", "不能有這些符號"),
])
async def test_cannot_create_always_says_why(env, text, reason):
    """11/08 實測：有搜尋結果時，不能新建也要說原因（原本只有找不到時才說）。"""
    app, data_dir, _, nas_dir, _ = env
    (nas_dir / "測試").mkdir()
    index = FolderIndex(data_dir / "folders.json", nas_dir)
    index.rescan()
    app.bot_data["folders"] = index
    ctx = DummyContext(app)
    user = DummyUser(2007, "表姊")
    _approve(app, user)
    await _send_photo(app, ctx, user, "e1", 10)

    await upload.handle_folder_text(DummyUpdate(user, DummyMessage(11, text, 2007, app.bot)), ctx)
    sent = app.bot.sent_messages[-1]
    assert reason in sent["text"]
    labels = [b.text for row in sent["reply_markup"].inline_keyboard for b in row]
    assert not any("新建" in t for t in labels)
    await app.bot_data["sessions"].get(2007).pipeline.drain()


@pytest.mark.asyncio
async def test_photos_during_processing_go_to_same_folder_next(env):
    """D24：上一批寫入中又傳照片 → 先收下排隊，上一批結束後接著放同一個資料夾。"""
    app, _, _, nas_dir, _ = env
    ctx = DummyContext(app)
    user = DummyUser(2004, "姊姊")
    session = await _open_session(app, ctx, user, "2026-08-01海邊")
    await _send_photo(app, ctx, user, "first", 10)
    await session.pipeline.settle()

    session.stage = "processing"  # 模擬正在寫入
    await _send_photo(app, ctx, user, "late", 11)
    sessions = app.bot_data["sessions"]
    assert sessions.get(2004) is session, "寫入中的批次不受影響"
    queued = sessions.get_queued(2004)
    assert queued is not None and queued.received_count == 1, "晚到的照片不可以漏收"

    session.stage = "debounce"
    await upload._finalize_upload(ctx, session, timed_out=False)
    assert sessions.get(2004) is queued
    assert queued.folder == "2026-08-01海邊" and queued.stage == "receiving_photos"
    assert any("又收到 1 張" in t for t in _texts(app, 2004))

    await queued.pipeline.settle()
    await upload._debounce_fire(ctx_with_job(ctx, 2004))
    assert len(list((nas_dir / "2026-08-01海邊").glob("*.jpg"))) == 2
    assert sessions.get(2004) is None


# ── 開新的資料夾：放在此資料夾／要建立子資料夾／加到以前資料夾內（12/26）──

PLACE_NEW = ["📥 放在此資料夾", "🗂️ 要建立子資料夾", "↪️ 放進別的資料夾裡", "↩️ 回到一開始"]
PLACE_DAY = ["↪️ 放進別的資料夾裡", "📥 放在此資料夾", "🗂️ 要建立子資料夾", "↩️ 回到一開始"]
PLACE_OLD = ["📥 放在此資料夾", "🗂️ 要建立子資料夾", "📂 加到以前資料夾內", "↩️ 回到一開始"]


def _labels(app):
    return [b.text for row in app.bot.sent_messages[-1]["reply_markup"].inline_keyboard for b in row]


async def _batch_with_folders(env, user, *folders):
    """傳一張照片、選資料夾畫面已經出現；folders 是 Drive 上原本就有的資料夾。"""
    app, data_dir, _, nas_dir, _ = env
    for f in folders:
        (nas_dir / f).mkdir(parents=True)
    index = FolderIndex(data_dir / "folders.json", nas_dir)
    index.rescan()
    app.bot_data["folders"] = index
    ctx = DummyContext(app)
    _approve(app, user)
    await _send_photo(app, ctx, user, f"new{user.id}", 10)
    await upload._picker_fire(ctx_with_job(ctx, user.id))

    async def type_(text):
        await upload.handle_folder_text(DummyUpdate(user, DummyMessage(11, text, user.id, app.bot)), ctx)
    return app, ctx, nas_dir, type_


async def _saved_in(app, ctx, user, folder):
    await app.bot_data["sessions"].get(user.id).pipeline.settle()
    await upload._debounce_fire(ctx_with_job(ctx, user.id))
    return len(list(folder.glob("*.jpg")))


@pytest.mark.asyncio
async def test_first_trip_creates_big_and_sub_from_new_button(env):
    """12/26 使用者的情境：第一次傳，大的和子資料夾都還沒有，從「開新的」一路走完。"""
    user = DummyUser(2101, "媽媽")
    app, ctx, root, type_ = await _batch_with_folders(env, user)
    await _press(app, ctx, user, "fp:new")
    await type_("2025-03-01-05 海島打球趣")
    assert _labels(app) == PLACE_NEW
    assert "找不到" not in _texts(app, 2101)[-1], "她本來就是要開新的，不用說找不到"
    await _press(app, ctx, user, "fp:withsub")
    assert "例如「第一天」" in _texts(app, 2101)[-1]
    await type_("第一天")
    assert await _saved_in(app, ctx, user, root / "2025-03-01-05 海島打球趣" / "第一天") == 1


@pytest.mark.asyncio
async def test_typed_day_name_can_go_into_old_folder_without_retyping(env):
    """12/26 媽媽：只打「第五天古城球場」，原本會直接建在最外層。"""
    user = DummyUser(2102, "媽媽")
    trip = "2025-03-01-05 海島打球趣"
    app, ctx, root, type_ = await _batch_with_folders(env, user, trip)
    await type_("第五天古城球場")
    assert _labels(app) == PLACE_DAY, "名稱像某一天，「放進旅行裡」排第一個"
    assert "看起來是某趟旅行的其中一天" in _texts(app, 2102)[-1]
    await _press(app, ctx, user, "fp:elsewhere")
    assert "要把「第五天古城球場」放進哪個以前的資料夾" in _texts(app, 2102)[-1]
    await type_("海島")
    assert _labels(app)[0] == f"📂 {trip}"
    await _press(app, ctx, user, "fp:parent:0")
    assert await _saved_in(app, ctx, user, root / trip / "第五天古城球場") == 1
    assert not (root / "第五天古城球場").exists()


@pytest.mark.asyncio
async def test_into_old_folder_reuses_same_named_sub(env):
    user = DummyUser(2103, "媽媽")
    app, ctx, root, type_ = await _batch_with_folders(env, user, "2025-03-01海島/第一天")
    await _press(app, ctx, user, "fp:new")
    await type_("第一天")
    assert "以前有這些跟「第一天」相近的資料夾" in _texts(app, 2103)[-1], "開新的也要先比對，避免重複建"
    await _press(app, ctx, user, "fp:create")
    assert _labels(app) == PLACE_DAY
    await _press(app, ctx, user, "fp:elsewhere")
    await type_("海島")
    await _press(app, ctx, user, "fp:parent:0")
    assert app.bot_data["sessions"].get(2103).folder == "2025-03-01海島\\第一天", "裡面已有同名的就直接放，不再問日期"
    assert await _saved_in(app, ctx, user, root / "2025-03-01海島" / "第一天") == 1


@pytest.mark.asyncio
async def test_into_old_folder_but_it_does_not_exist_yet(env):
    """先打了「第一天」、選加到以前的，才發現旅行資料夾還沒有：兩層一起建，名稱一樣不用重打。"""
    user = DummyUser(2104, "爸爸")
    app, ctx, root, type_ = await _batch_with_folders(env, user)
    await type_("第一天")
    await _press(app, ctx, user, "fp:elsewhere")
    await type_("2025-03-01海島")
    assert "➕ 新建「2025-03-01海島」再放進去" in _labels(app)
    await _press(app, ctx, user, "fp:newparent")
    assert await _saved_in(app, ctx, user, root / "2025-03-01海島" / "第一天") == 1


@pytest.mark.asyncio
async def test_changing_mind_does_not_carry_old_name(env):
    """選了「加到以前的」又重打另一個名稱：不可以把前一個名稱帶過去。"""
    user = DummyUser(2105, "阿姨")
    app, ctx, root, type_ = await _batch_with_folders(env, user)
    await type_("2026-12-01打錯")
    await _press(app, ctx, user, "fp:elsewhere")
    await _press(app, ctx, user, "fp:back")
    await _press(app, ctx, user, "fp:new")
    await type_("2026-12-02正確")
    await _press(app, ctx, user, "fp:withsub")
    await type_("2026-12-02早上")
    assert app.bot_data["sessions"].get(2105).folder == "2026-12-02正確\\2026-12-02早上"
    await app.bot_data["sessions"].get(2105).pipeline.drain()


@pytest.mark.asyncio
async def test_into_old_folder_lists_existing_subs(env):
    """跟以前一樣要帶出裡面已建的子資料夾：名稱記得不完整時，點既有的，不要多建一個。"""
    user = DummyUser(2106, "媽媽")
    trip = "2025-03-01-05 海島打球趣"
    app, ctx, root, type_ = await _batch_with_folders(env, user, f"{trip}/第五天古城球場", f"{trip}/第一天")

    async def pick_trip():
        await _press(app, ctx, user, "fp:new")
        await type_("古城")
        await _press(app, ctx, user, "fp:create")
        await _press(app, ctx, user, "fp:elsewhere")
        await type_("海島")
        await _press(app, ctx, user, "fp:parent:0")

    await pick_trip()
    labels = _labels(app)
    assert sorted(labels[:2]) == ["📥 第一天", "📥 第五天古城球場"]
    assert labels[2:4] == ["➕ 都不是，新建「古城」", "↩️ 換別的資料夾"]

    await _press(app, ctx, user, "fp:sub")  # 換上層時，打過的名稱還在
    assert "要把「古城」放進哪個以前的資料夾" in _texts(app, 2106)[-1]
    await type_("海島")
    await _press(app, ctx, user, "fp:parent:0")
    await _press(app, ctx, user, f"fp:pick:{labels.index('📥 第五天古城球場')}")
    assert await _saved_in(app, ctx, user, root / trip / "第五天古城球場") == 1

    await _send_photo(app, ctx, user, "again", 30)  # 真的要新建也可以
    await upload._picker_fire(ctx_with_job(ctx, 2106))
    await pick_trip()
    await _press(app, ctx, user, "fp:create")
    assert await _saved_in(app, ctx, user, root / trip / "古城") == 1


@pytest.mark.asyncio
async def test_into_old_means_subfolders_of_this_folder(env):
    """12/26 手機實測：「加到以前資料夾內」不可以列最外層的。新資料夾裡面一定是空的，所以不給這顆；萬一裡面已經空了，就說沒有、請人自己打。"""
    user = DummyUser(2107, "爸爸")
    app, ctx, root, type_ = await _batch_with_folders(env, user, "2026-07-02金門/第一天")
    await _press(app, ctx, user, "fp:new")
    await type_("2026-12-26測試旅行")
    assert "📂 加到以前資料夾內" not in _labels(app)
    await _press(app, ctx, user, "fp:intoold")
    assert _texts(app, 2107)[-1].startswith("「2026-12-26測試旅行」裡面沒有舊資料夾")
    assert _labels(app) == ["↩️ 回到一開始"], "不可以列出最外層的資料夾"
    await type_("第一天")
    assert await _saved_in(app, ctx, user, root / "2026-12-26測試旅行" / "第一天") == 1


@pytest.mark.asyncio
async def test_old_trip_asks_place_and_lists_its_own_subs(env):
    """第二天補傳：點到裡面有子資料夾的舊資料夾，一樣問三個選項；沒有子資料夾的照舊一點就放。"""
    user = DummyUser(2108, "媽媽")
    trip = "2025-03-01-05 海島打球趣"
    app, ctx, root, type_ = await _batch_with_folders(env, user, f"{trip}/第一天", "2026-12-25聚餐")
    await type_("海島")
    await _press(app, ctx, user, "fp:pick:0")
    assert _labels(app) == PLACE_OLD
    await _press(app, ctx, user, "fp:intoold")
    assert _labels(app)[:2] == ["📥 第一天", "↩️ 回上一步"]
    await _press(app, ctx, user, "fp:create")
    assert _labels(app) == PLACE_OLD, "回上一步"
    await _press(app, ctx, user, "fp:withsub")
    await type_("第二天")
    assert await _saved_in(app, ctx, user, root / trip / "第二天") == 1

    await _send_photo(app, ctx, user, "here", 30)
    await upload._picker_fire(ctx_with_job(ctx, 2108))
    await type_("海島")
    names = [p.split("\\")[-1] for p in ctx.user_data["picker"]["choices"]]
    await _press(app, ctx, user, f"fp:pick:{names.index(trip)}")
    await _press(app, ctx, user, "fp:here")
    assert await _saved_in(app, ctx, user, root / trip) == 1

    await _send_photo(app, ctx, user, "dinner", 40)
    await upload._picker_fire(ctx_with_job(ctx, 2108))
    await type_("聚餐")
    await _press(app, ctx, user, "fp:pick:0")
    assert await _saved_in(app, ctx, user, root / "2026-12-25聚餐") == 1


# ── 扮演家人走一遍找到的問題（12/26）──────────────────────

@pytest.mark.asyncio
async def test_old_screen_button_never_puts_photos_in_wrong_folder(env):
    """往上捲按「阿姨聚餐」，照片卻存進「金門」：編號對到了新畫面。只留一個畫面，舊的不算數。"""
    user = DummyUser(2201, "媽媽")
    app, ctx, root, type_ = await _batch_with_folders(env, user, "2026-01-01阿姨聚餐", "2026-02-02金門")
    app.bot_data["members"].push_recent_folder(2201, "2026-01-01阿姨聚餐", None, 5)
    await _send_photo(app, ctx, user, "more", 12)
    await upload._picker_fire(ctx_with_job(ctx, 2201))
    first = ctx.user_data["picker_msg"]
    assert _labels(app)[0] == "📥 2026-01-01阿姨聚餐"
    await type_("金門")
    assert any(e["message_id"] == first for e in app.bot.edited_messages), "換下一步就收掉前一個畫面的按鈕"

    n = len(app.bot.sent_messages)
    await _press(app, ctx, user, "fp:pick:0", first)  # 萬一沒刪成功、還是被按到
    assert app.bot_data["sessions"].get(2201).folder is None, "不可以照新畫面的編號放進金門"
    assert len(app.bot.sent_messages) == n + 1 and _labels(app)[0] == "📥 2026-02-02金門", "重發目前這一步"
    await _press(app, ctx, user, "fp:pick:0")
    assert app.bot_data["sessions"].get(2201).folder == "2026-02-02金門"
    await app.bot_data["sessions"].get(2201).pipeline.drain()


@pytest.mark.asyncio
async def test_photos_arriving_midway_keep_the_current_step(env):
    """照片多、邊傳邊選：又來照片時原本會打回一開始，接著打的「第一天」就建在最外層。"""
    user = DummyUser(2202, "媽媽")
    app, ctx, root, type_ = await _batch_with_folders(env, user)
    await _press(app, ctx, user, "fp:new")
    await type_("2026-12-26旅行")
    await _press(app, ctx, user, "fp:withsub")
    await _send_photo(app, ctx, user, "late1", 12)
    await _send_photo(app, ctx, user, "late2", 13)
    await upload._picker_fire(ctx_with_job(ctx, 2202))
    assert "「2026-12-26旅行」裡面的新資料夾要叫什麼" in _texts(app, 2202)[-1], "移到最下面，還是同一步"
    await type_("第一天")
    assert await _saved_in(app, ctx, user, root / "2026-12-26旅行" / "第一天") == 3
    assert not (root / "第一天").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["button", "取消", "上一步"])
async def test_can_always_go_back_to_start(env, how):
    user = DummyUser(2203, "爸爸")
    app, ctx, root, type_ = await _batch_with_folders(env, user)
    await _press(app, ctx, user, "fp:new")
    if how == "button":
        await _press(app, ctx, user, "fp:back")
    else:
        await type_(how)
    assert _texts(app, 2203)[-1] == "收到 1 張！要放進哪個資料夾？"
    await app.bot_data["sessions"].get(2203).pipeline.drain()


@pytest.mark.asyncio
async def test_leftover_progress_does_not_leak_into_next_batch(env):
    """上一批選到一半、逾時清掉；下一批要從第一個畫面開始，打的字也不可以當成上一批的子資料夾。"""
    user = DummyUser(2204, "阿姨")
    app, ctx, root, type_ = await _batch_with_folders(env, user)
    await _press(app, ctx, user, "fp:new")
    await type_("2026-12-01上一批")
    await _press(app, ctx, user, "fp:withsub")
    await upload._discard_pending(ctx, app.bot_data["sessions"].get(2204), by_user=False)
    await _send_photo(app, ctx, user, "next", 20)
    await upload._picker_fire(ctx_with_job(ctx, 2204))
    assert _texts(app, 2204)[-1] == "收到 1 張！要放進哪個資料夾？"
    await type_("2026-12-26新的")
    assert _labels(app) == PLACE_NEW
    await app.bot_data["sessions"].get(2204).pipeline.drain()


@pytest.mark.asyncio
async def test_stale_buttons_always_get_an_answer(env):
    user = DummyUser(2205, "媽媽")
    app, ctx, root, type_ = await _batch_with_folders(env, user, "2026-01-01聚餐")
    old = ctx.user_data["picker_msg"]
    ctx.user_data.clear()  # 機器人重開過
    await _press(app, ctx, user, "fp:new", old)
    assert _texts(app, 2205)[-1] == "收到 1 張！要放進哪個資料夾？", "重發畫面讓人重選"
    await type_("聚餐")
    screen = ctx.user_data["picker_msg"]
    await _press(app, ctx, user, "fp:pick:0")
    n = len(app.bot.sent_messages)
    await _press(app, ctx, user, "fp:pick:0", screen)
    assert len(app.bot.sent_messages) == n, "手快多按一下，不用再吵"
    assert await _saved_in(app, ctx, user, root / "2026-01-01聚餐") == 1
    await _press(app, ctx, user, "fp:pick:0", screen)
    assert "這個畫面已經過期了" in _texts(app, 2205)[-1]


@pytest.mark.asyncio
async def test_recent_list_is_not_filled_by_one_trip(env):
    """一趟旅行傳了好幾天：只列最近那一天＋旅行本身，其他位子留給別的資料夾。"""
    user = DummyUser(2206, "媽媽")
    app, ctx, root, type_ = await _batch_with_folders(env, user, "2025-03-01海島/第三天")
    for name in ("2026-10-09南橫", "2025-03-01海島\\第一天", "2025-03-01海島\\第二天", "2025-03-01海島\\第三天"):
        app.bot_data["members"].push_recent_folder(2206, name, None, 5)
    await _press(app, ctx, user, "fp:back")
    assert _labels(app)[:3] == ["📥 第三天（在「2025-03-01海島」裡）", "📥 2025-03-01海島", "📥 2026-10-09南橫"]
    await app.bot_data["sessions"].get(2206).pipeline.drain()


@pytest.mark.asyncio
@pytest.mark.parametrize("has_sub", [True, False])
async def test_correction_from_trip_into_its_own_sub(env, has_sub):
    """放進旅行最外層才發現要放「第一天」：清單要有那趟旅行，點了可以選或新建裡面的子資料夾。"""
    from state import CompletedBatch
    from test_antigravity_e2e_suite import DummyCallbackQuery, drain_background_tasks

    app, data_dir, _, root, _ = env
    trip = root / "2025-03-01海島"
    (trip / "第一天" if has_sub else trip).mkdir(parents=True)
    index = FolderIndex(data_dir / "folders.json", root)
    index.rescan()
    app.bot_data["folders"] = index
    ctx = DummyContext(app)
    user = DummyUser(2207, "媽媽")
    _approve(app, user)
    photo = trip / "a.jpg"
    photo.write_bytes(b"x")
    app.bot_data["members"].push_recent_folder(2207, trip.name, None, 5)
    app.bot_data["sessions"].set_last_batch(CompletedBatch(
        telegram_id=2207, folder=trip.name, destination_label="Google Drive", files=[],
        written_paths={"Google Drive": [("fid", photo)]}, completed_at=datetime.now(),
    ))
    m = DummyMessage(20, "", 2207, app.bot)
    await upload.handle_correction_button(DummyUpdate(user, m, DummyCallbackQuery("correction", user, m)), ctx)
    assert _labels(app)[0] == "📥 2025-03-01海島"
    await _press(app, ctx, user, "fp:pick:0")
    assert _labels(app) == PLACE_OLD
    if has_sub:
        await _press(app, ctx, user, "fp:intoold")
        await _press(app, ctx, user, "fp:pick:0")
    else:
        await _press(app, ctx, user, "fp:withsub")
        await upload.handle_folder_text(DummyUpdate(user, DummyMessage(21, "第一天", 2207, app.bot)), ctx)
    await drain_background_tasks(app)
    assert (trip / "第一天" / "a.jpg").exists()


# ── 這批傳錯了：一批就是一批（12/26 手機實測）────────────────

async def _upload(app, ctx, user, ids, folder, dup=None):
    """傳 ids 這幾張、放進 folder；有重複時 dup 是要按的按鈕。回傳完成訊息的編號。"""
    for i, fid in enumerate(ids):
        await _send_photo(app, ctx, user, fid, 100 + i)
    await upload.on_folder_chosen(ctx, user.id, folder)
    session = app.bot_data["sessions"].get(user.id)
    await session.pipeline.settle()
    await upload._debounce_fire(ctx_with_job(ctx, user.id))
    if dup is not None:
        from test_antigravity_e2e_suite import DummyCallbackQuery
        m = DummyMessage(1, "", user.id, app.bot)
        await dup(DummyUpdate(user, m, DummyCallbackQuery("dup", user, m)), ctx)
    return [m for m in app.bot.sent_messages if m["chat_id"] == user.id][-1]


async def _correct(app, ctx, user, done, folder):
    """按 done 那一則的「↩️ 這批傳錯了」，改放到 folder。"""
    from test_antigravity_e2e_suite import DummyCallbackQuery, drain_background_tasks
    q = DummyCallbackQuery("correction", user, done["msg"])
    await upload.handle_correction_button(DummyUpdate(user, done["msg"], q), ctx)
    pick = DummyUpdate(user, done["msg"], DummyCallbackQuery("x", user, done["msg"]))
    await upload.finish_correction_pick(pick, ctx, folder)
    await drain_background_tasks(app)
    return _texts(app, user.id)[-1]


@pytest.fixture
def mom(env):
    app, _, _, root, _ = env
    user = DummyUser(2301, "媽媽")
    _approve(app, user)
    return app, DummyContext(app), user, root


@pytest.mark.asyncio
async def test_correction_moves_whole_batch_including_duplicates(mom):
    """傳 3 張、其中 1 張資料夾本來就有：按傳錯了要 3 張一起過去，不能只轉新存的 2 張。"""
    app, ctx, user, root = mom
    await _upload(app, ctx, user, ["a"], "2026-01-01甲")
    done = await _upload(app, ctx, user, ["a", "b", "c"], "2026-01-01甲", dup=upload.handle_duplicate_skip)
    assert "完成！2 張" in done["text"]
    text = await _correct(app, ctx, user, done, "2026-01-02乙")
    assert "把這 3 張改放到「2026-01-02乙」" in text
    assert len(list((root / "2026-01-02乙").glob("*.jpg"))) == 3
    rows = app.bot_data["logs"].cleanup_list.read_all_rows()
    assert len(rows) == 2, "更早就在「甲」的那張不列進待清理，免得管理員刪掉對的照片"
    admin = [m["text"] for m in app.bot.sent_messages if m["chat_id"] == 999999][-1]
    assert "3 張已從「2026-01-01甲」複製到「2026-01-02乙」" in admin
    assert "2 張舊檔要你手動刪" in admin and "另外 1 張" in admin


@pytest.mark.asyncio
async def test_all_duplicates_batch_can_still_be_moved(mom):
    """12/26 使用者實測：全部都重複、選不用存 → 原本說「完成！0 張」，再按傳錯了就轉 0 張。"""
    app, ctx, user, root = mom
    await _upload(app, ctx, user, ["a"], "2026-01-01甲")
    done = await _upload(app, ctx, user, ["a"], "2026-01-01甲", dup=upload.handle_duplicate_skip)
    assert "這 1 張「2026-01-01甲」裡本來就有了" in done["text"] and "0 張" not in done["text"]
    assert "把這 1 張改放到「2026-01-02乙」" in await _correct(app, ctx, user, done, "2026-01-02乙")
    assert len(list((root / "2026-01-02乙").glob("*.jpg"))) == 1
    # 乙也不對，再改到丙：這次乙的那張是剛剛放的，要列清理
    again = [m for m in app.bot.sent_messages if m["chat_id"] == user.id][-1]
    assert "把這 1 張" in await _correct(app, ctx, user, again, "2026-01-03丙")
    assert [r["待刪位置"] for r in app.bot_data["logs"].cleanup_list.read_all_rows()] == [str(root / "2026-01-02乙")]


@pytest.mark.asyncio
async def test_correction_does_not_store_twice_when_target_has_it(mom):
    app, ctx, user, root = mom
    await _upload(app, ctx, user, ["a"], "2026-01-02乙")
    done = await _upload(app, ctx, user, ["a", "b"], "2026-01-01甲")
    text = await _correct(app, ctx, user, done, "2026-01-02乙")
    assert "把這 2 張" in text and "其中 1 張那裡本來就有" in text
    assert len(list((root / "2026-01-02乙").glob("*.jpg"))) == 2, "不可以多一份 _(2)"


@pytest.mark.asyncio
async def test_correction_button_moves_the_batch_of_that_message(mom):
    """往上捲按較早那批的「傳錯了」：原本搬走的是最近一批，也就是另一批照片。"""
    app, ctx, user, root = mom
    first = await _upload(app, ctx, user, ["a", "b"], "2026-01-01甲")
    await _upload(app, ctx, user, ["c"], "2026-01-05丁")
    await _correct(app, ctx, user, first, "2026-01-02乙")
    assert len(list((root / "2026-01-02乙").glob("*.jpg"))) == 2
    assert {r["待刪位置"] for r in app.bot_data["logs"].cleanup_list.read_all_rows()} == {str(root / "2026-01-01甲")}

    from test_antigravity_e2e_suite import DummyCallbackQuery
    q = DummyCallbackQuery("correction", user, first["msg"])
    await upload.handle_correction_button(DummyUpdate(user, first["msg"], q), ctx)
    assert "這批已經改放過了" in _texts(app, user.id)[-1]


@pytest.mark.asyncio
async def test_correction_says_when_some_failed(mom, monkeypatch):
    app, ctx, user, root = mom
    monkeypatch.setattr(upload.config if hasattr(upload, "config") else app.bot_data["config"], "RETRY_DELAYS", [0, 0, 0])
    done = await _upload(app, ctx, user, ["a", "b"], "2026-01-01甲")
    sorted((root / "2026-01-01甲").glob("*.jpg"))[0].unlink()  # 有人在 Drive 上刪掉了
    text = await _correct(app, ctx, user, done, "2026-01-02乙")
    assert "把這 1 張" in text and "還有 1 張沒有轉成功" in text


# ── 管理員通知要跟事實一致（12/26）────────────────────────

def _admin(app):
    return [m["text"] for m in app.bot.sent_messages if m["chat_id"] == 999999]


@pytest.fixture
def flaky(monkeypatch, mom):
    """讓某一張寫入失敗指定次數；mom 先載好，config 已經換成測試路徑。"""
    import storage
    app = mom[0]
    monkeypatch.setattr(app.bot_data["config"], "RETRY_DELAYS", [0, 0, 0])
    real, left = storage.copy_file, {}

    def copy_file(src, dest_dir, name):
        for fid, n in left.items():
            if fid in str(src) and n > 0:
                left[fid] -= 1
                raise OSError("Google Drive 暫時不能寫入")
        return real(src, dest_dir, name)
    monkeypatch.setattr(storage, "copy_file", copy_file)
    return left


@pytest.mark.asyncio
async def test_retry_only_the_failed_photo(mom, flaky):
    """一小批 3 張裡 1 張第一輪失敗：原本整批重來，Drive 多出 2 張 _(2)，通知卻說 3 張。"""
    app, ctx, user, root = mom
    flaky["BAD"] = 3
    await _upload(app, ctx, user, ["a", "BAD", "c"], "2026-01-01甲")
    assert len(list((root / "2026-01-01甲").glob("*.jpg"))) == 3
    assert "有 1 張暫時存不進" in _admin(app)[0] and "上傳成功：3 張" in _admin(app)[-1]


@pytest.mark.asyncio
async def test_final_failure_is_reported_and_restart_really_recovers(mom, flaky):
    """一直存不進去：要告訴管理員最後結果；說「重開機器人會補存」就真的要補得到，而且不重複。"""
    from bot import startup_recover_temp
    app, ctx, user, root = mom
    folder = root / "2026-01-01甲"
    flaky["BAD"] = 99
    done = await _upload(app, ctx, user, ["a", "BAD", "c"], "2026-01-01甲")
    assert "有 1 張還沒存進" in done["text"] and "其他 2 張已經存好了" in done["text"]
    assert "有 1 張重試後還是存不進" in _admin(app)[-1]
    row = app.bot_data["logs"].upload_log.read_all_rows()[-1]
    assert (row["張數"], row["結果"]) == ("2", "部分失敗")

    flaky.clear()
    await startup_recover_temp(app)
    assert len(list(folder.glob("*.jpg"))) == 3, "只補沒存進去的那一張"
    assert "1 張已補存到「2026-01-01甲」" in _admin(app)[-1]


@pytest.mark.asyncio
async def test_skipping_duplicates_does_not_discard_failed_photos(mom, flaky):
    """同一批有重複、又有存不進去的：選「不用存」時原本把整個暫存夾清掉，那張照片就沒了。"""
    app, ctx, user, root = mom
    await _upload(app, ctx, user, ["a"], "2026-01-01甲")
    flaky["BAD"] = 99
    done = await _upload(app, ctx, user, ["a", "BAD"], "2026-01-01甲", dup=upload.handle_duplicate_skip)
    assert "有 1 張還沒存進" in done["text"]
    from pathlib import Path
    left = [p.name for p in Path(app.bot_data["config"].TEMP_DIR).rglob("*.jpg")]
    assert left == ["BAD.jpg"], "存不進去的要留著等補存"


@pytest.mark.asyncio
async def test_failed_extra_copy_is_not_reported_as_success(mom, flaky):
    """選「還是存一份」卻存不進去：原本照樣通知「已另存副本」和「上傳成功」。"""
    app, ctx, user, root = mom
    await _upload(app, ctx, user, ["a"], "2026-01-01甲")
    n = len(_admin(app))
    for i, fid in enumerate(["a"]):
        await _send_photo(app, ctx, user, fid, 200 + i)
    await upload.on_folder_chosen(ctx, user.id, "2026-01-01甲")
    await app.bot_data["sessions"].get(user.id).pipeline.settle()
    await upload._debounce_fire(ctx_with_job(ctx, user.id))
    flaky["a.jpg"] = 99
    from test_antigravity_e2e_suite import DummyCallbackQuery
    m = DummyMessage(1, "", user.id, app.bot)
    await upload.handle_duplicate_copy(DummyUpdate(user, m, DummyCallbackQuery("dup", user, m)), ctx)
    text = "\n".join(_admin(app)[n:])
    assert "上傳成功" not in text and "還是存一份" not in text
    assert "有 1 張重試後還是存不進" in text
    assert not app.bot_data["logs"].cleanup_list.read_all_rows()


@pytest.mark.asyncio
async def test_network_blip_is_not_reported_as_program_error(mom):
    """背景等訊息時斷線會自己接回，不要說成「未預期的程式例外」；真的出錯的照樣要用 🔴。"""
    from types import SimpleNamespace
    from telegram.error import BadRequest, NetworkError, TimedOut
    import bot
    app, ctx, user, _ = mom

    async def report(err, update=None, job=None):
        await bot.on_error(update, SimpleNamespace(error=err, application=app, job=job))
        return _admin(app)[-1]

    for err in (NetworkError("httpx.ReadError: "), NetworkError("Bad Gateway"), TimedOut()):
        text = await report(err)
        assert text.startswith("⚪ 網路短暫中斷") and "程式例外" not in text
    assert "🔴 未預期的程式例外" in await report(BadRequest("Chat not found"))
    assert "🔴 未預期的程式例外" in await report(ValueError("壞掉了"))
    assert "🔴 未預期的程式例外" in await report(NetworkError("x"), job=object())
    assert "🔴 未預期的程式例外" in await report(NetworkError("x"), update=object())


@pytest.mark.asyncio
async def test_old_screens_stay_with_what_was_chosen(env):
    """12/27：舊訊息不要消失，讓人記得點了什麼；按鈕收掉、補一行選了什麼。同一題移到最下面才刪。"""
    user = DummyUser(2302, "媽媽")
    app, ctx, root, type_ = await _batch_with_folders(env, user)
    first = ctx.user_data["picker_msg"]
    await _press(app, ctx, user, "fp:new")
    asked = ctx.user_data["picker_msg"]
    await type_("2026-12-27旅行")
    place = ctx.user_data["picker_msg"]
    await _press(app, ctx, user, "fp:back")
    kept = {e["message_id"]: e["text"] for e in app.bot.edited_messages}
    assert kept[first] == "收到 1 張！要放進哪個資料夾？\n👉 你選了：➕ 開新的資料夾"
    assert kept[asked].startswith("請打新資料夾的名稱") and "你選了" not in kept[asked], "打的字本來就看得到"
    assert kept[place].endswith("👉 你選了：↩️ 回到一開始")
    assert app.bot.deleted_messages == []

    start = ctx.user_data["picker_msg"]
    await _send_photo(app, ctx, user, "more", 12)
    await upload._picker_fire(ctx_with_job(ctx, 2302))
    assert app.bot.deleted_messages == [(2302, start)], "同一題移到最下面，不用留兩份"

    await type_("2026-12-27旅行")
    last = ctx.user_data["picker_msg"]
    await _press(app, ctx, user, "fp:here")
    assert {e["message_id"]: e["text"] for e in app.bot.edited_messages}[last].endswith("👉 你選了：📥 放在此資料夾")
    await app.bot_data["sessions"].get(2302).pipeline.drain()


@pytest.mark.asyncio
async def test_duplicate_question_keeps_the_answer(mom):
    """「還要再存一份嗎？」也要留著、寫上選了什麼。"""
    from test_antigravity_e2e_suite import DummyCallbackQuery
    app, ctx, user, _ = mom
    await _upload(app, ctx, user, ["a"], "2026-01-01甲")
    ask = await _upload(app, ctx, user, ["a"], "2026-01-01甲")
    assert "還要再存一份嗎" in ask["text"]
    await upload.handle_duplicate_skip(DummyUpdate(user, ask["msg"], DummyCallbackQuery("x", user, ask["msg"])), ctx)
    kept = {e["message_id"]: e["text"] for e in app.bot.edited_messages}[ask["msg"].message_id]
    assert kept == ask["text"] + "\n👉 你選了：❌ 不用了，跳過"


# ── 把真的程式跑起來弄壞它，找到的問題（12/27）──────────────

@pytest.mark.asyncio
async def test_restart_midway_does_not_store_twice(mom):
    """存到一半被關掉：已經存好的暫存檔還在，重開後不可以再存一份；只寫了一半的要列出來。"""
    from pathlib import Path
    import storage
    from bot import startup_recover_temp
    app, ctx, user, root = mom
    temp = Path(app.bot_data["config"].TEMP_DIR) / "2301_媽媽" / "20260101_0000_甲"
    storage.write_session_info(temp, {"folder": "2026-01-01甲", "name": "媽媽"})
    for n in "abc":
        (temp / f"{n}.jpg").write_bytes(n.encode() * 500)
    folder = root / "2026-01-01甲"
    a = storage.copy_file(temp / "a.jpg", folder, storage.build_filename(datetime(2026, 1, 1), source_path=temp / "a.jpg"))
    half = folder / storage.build_filename(datetime(2026, 1, 1), source_path=temp / "b.jpg")
    half.write_bytes(b"b" * 100)
    await startup_recover_temp(app)
    good = [p for p in folder.iterdir() if p != half]
    assert a in good and len(good) == 3, "只補沒存好的"
    assert [r["檔名"] for r in app.bot_data["logs"].cleanup_list.read_all_rows()] == [half.name]
    assert "3 張都在「2026-01-01甲」了（1 張關掉前就存好，這次補存 2 張）" in _admin(app)[-1]
    assert "你那 3 張都在「2026-01-01甲」裡了" in _texts(app, user.id)[-1]


@pytest.mark.asyncio
async def test_photos_not_yet_downloaded_survive_restart(mom):
    """收到了、還沒下載完就被關掉：Telegram 不會再送，要自己記得去補下載。"""
    from pathlib import Path
    import storage
    app, ctx, user, _ = mom
    temp = Path(app.bot_data["config"].TEMP_DIR) / "2301_媽媽" / "20260101_0000_待選資料夾"
    storage.write_session_info(temp, {"folder": None, "name": "媽媽"})
    for fid in ("a", "b", "c"):
        storage.note_received(temp, fid)
    storage.note_downloaded(temp, "a")
    (temp / "a.jpg").write_bytes(b"a")
    with open(temp / storage.RECEIVED_FILENAME, "a", encoding="utf-8") as f:
        f.write('{"got": "半')  # 最後一行只寫了一半
    assert await upload.restore_pending_batches(ctx) == 1
    session = app.bot_data["sessions"].get(user.id)
    await session.pipeline.settle()
    assert session.received_count == 3 and all(rf.downloaded for rf in session.files)
    assert storage.missing_downloads(temp) == [], "半行後面接著寫的也要讀得到"


@pytest.mark.asyncio
async def test_photo_telegram_cannot_give_is_told_once(mom, monkeypatch):
    """選好資料夾的批次，重開後有一張補下載不到：說清楚、半截檔不可以存進去、下次重開不再講。"""
    from pathlib import Path
    import storage
    from bot import startup_recover_temp
    app, ctx, user, root = mom
    temp = Path(app.bot_data["config"].TEMP_DIR) / "2301_媽媽" / "20260101_0000_甲"
    storage.write_session_info(temp, {"folder": "2026-01-01甲", "name": "媽媽"})
    for fid in ("a", "b"):
        storage.note_received(temp, fid)
    storage.note_downloaded(temp, "a")
    (temp / "a.jpg").write_bytes(b"a" * 100)
    (temp / "b.jpg").write_bytes(b"b")  # 只下載到一半

    async def gone(file_id):
        raise RuntimeError("file is temporarily unavailable")
    monkeypatch.setattr(app.bot, "get_file", gone)
    app.bot_data["config"].DOWNLOAD_RETRY_TIMES = 1
    await startup_recover_temp(app)
    assert len(list((root / "2026-01-01甲").iterdir())) == 1
    told = [t for t in _texts(app, user.id) if "1 張" in t and "沒" in t]
    assert told and storage.missing_downloads(temp) == []


@pytest.mark.asyncio
async def test_correction_continues_after_restart(mom, monkeypatch):
    """「這批傳錯了」轉到一半被關掉：重開後接著轉完、清單不重複、一定告訴兩邊結果。"""
    import storage
    app, ctx, user, root = mom
    done = await _upload(app, ctx, user, ["a", "b", "c"], "2026-01-01甲")
    batch = app.bot_data["sessions"].get_batch_for_message(user.id, done["msg"].message_id)
    config = app.bot_data["config"]
    path = upload._save_correction(config, user.id, batch, "2026-01-02乙")
    first = batch.written_paths["Google Drive"][0][1]
    storage.copy_file(first, root / "2026-01-02乙", first.name)  # 關掉前只轉了一張
    await upload.resume_corrections(ctx)
    assert len(list((root / "2026-01-02乙").glob("*.jpg"))) == 3
    assert len(app.bot_data["logs"].cleanup_list.read_all_rows()) == 3 and not path.exists()
    assert "把這 3 張改放到「2026-01-02乙」" in _texts(app, user.id)[-1] and "本來就有" not in _texts(app, user.id)[-1]


@pytest.mark.asyncio
async def test_correction_cancel_and_new_batch_comes_back(mom):
    """還沒選資料夾就按上一批的「傳錯了」：按不改了、或轉完，這一批的畫面都要回來。"""
    from test_antigravity_e2e_suite import DummyCallbackQuery
    app, ctx, user, root = mom
    done = await _upload(app, ctx, user, ["a"], "2026-01-01甲")
    await _send_photo(app, ctx, user, "new", 50)
    await upload._picker_fire(ctx_with_job(ctx, user.id))

    async def wrong():
        await upload.handle_correction_button(
            DummyUpdate(user, done["msg"], DummyCallbackQuery("correction", user, done["msg"])), ctx)
    await wrong()
    assert _labels(app)[-1] == "❌ 不改了"
    await _send_photo(app, ctx, user, "new2", 51)
    await upload._picker_fire(ctx_with_job(ctx, user.id))
    assert _texts(app, user.id)[-1] == "這批要改放到哪個資料夾？", "選到一半不可以被新的照片打斷"
    await _press(app, ctx, user, "fp:cancel")
    assert _texts(app, user.id)[-2:] == ["好的，不改了，照片還是在「2026-01-01甲」", "收到 2 張！要放進哪個資料夾？"]
    assert ctx.user_data.get(upload.AWAITING_CORRECTION_FLAG) is False
    await wrong()
    assert _labels(app)[-1] == "❌ 不改了", "按過不改了，還可以再改"
    await app.bot_data["sessions"].get(user.id).pipeline.drain()


@pytest.mark.asyncio
async def test_lost_picker_and_expired_question(mom):
    """選資料夾畫面送失敗要排下一次；「還要再存一份嗎」過期了要有回應，手快多按則不吵。"""
    from telegram.error import Forbidden
    from test_antigravity_e2e_suite import DummyCallbackQuery
    app, ctx, user, _ = mom
    await _send_photo(app, ctx, user, "x", 10)
    app.bot.send_error = Forbidden("送不出去")
    await upload._picker_fire(ctx_with_job(ctx, user.id))
    app.bot.send_error = None
    assert app.job_queue.get_jobs_by_name(f"picker:{user.id}"), "要再送一次，不能停在那裡"
    await app.bot_data["sessions"].get(user.id).pipeline.drain()

    m = DummyMessage(777, "還要再存一份嗎？", user.id, app.bot)
    await upload.handle_duplicate_skip(DummyUpdate(user, m, DummyCallbackQuery("x", user, m)), ctx)
    assert "這題已經過期了" in _texts(app, user.id)[-1]


@pytest.mark.asyncio
async def test_send_retries_network_errors_only(monkeypatch):
    import notify
    from telegram.error import BadRequest, NetworkError

    async def no_wait(_):
        pass
    monkeypatch.setattr(notify.asyncio, "sleep", no_wait)
    calls = []

    def flaky(errors):
        async def send():
            calls.append(1)
            if errors:
                raise errors.pop(0)
            return "ok"
        return send
    assert await notify.send_with_retry(flaky([NetworkError("斷線"), NetworkError("斷線")])) == "ok" and len(calls) == 3
    calls.clear()
    with pytest.raises(BadRequest):
        await notify.send_with_retry(flaky([BadRequest("太長")]))
    assert len(calls) == 1


def test_same_name_saved_at_the_same_time_keeps_both(tmp_path, monkeypatch):
    """兩個人同時存同名、不同內容的文件：不可以拿到同一個檔名、蓋掉一份。"""
    import threading
    import storage
    gate = threading.Barrier(2, timeout=5)
    real = storage.shutil.copy2

    def together(src, dst):
        gate.wait()  # 兩邊都決定好檔名了，才真的寫下去
        return real(src, dst)
    monkeypatch.setattr(storage.shutil, "copy2", together)
    for n in "ab":
        (tmp_path / n).write_text(n)
    ts = [threading.Thread(target=storage.copy_file, args=(tmp_path / n, tmp_path / "out", "收據.pdf")) for n in "ab"]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(p.read_text() for p in (tmp_path / "out").iterdir()) == ["a", "b"]


@pytest.mark.asyncio
async def test_damaged_member_list_is_kept_and_restored(mom, tmp_path):
    import json
    from bot import startup_restore_members
    from handlers import admin
    from members import MembersStore
    app, *_ = mom
    good = {str(i): {"name": f"家人{i}", "telegram_id": i, "joined_at": "x", "status": "已開通"} for i in (1, 2)}
    path = tmp_path / "m" / "members.json"
    path.parent.mkdir()
    path.write_text(json.dumps(good, ensure_ascii=False)[:-9], encoding="utf-8")
    backup = admin.backup_root(app.bot_data["config"])
    for day, text in (("2026-12-20", json.dumps(good)), ("2026-12-27", "{壞")):
        (backup / day).mkdir(parents=True)
        (backup / day / "members.json").write_text(text, encoding="utf-8")
    app.bot_data["members"] = store = MembersStore(path)
    assert store.damaged_copy.exists() and store.get(1) is None
    await startup_restore_members(app)
    assert store.is_approved(1) and store.is_approved(2) and MembersStore(path).get(2).name == "家人2"
    assert "已用 2026-12-20 的備份還原 2 位成員" in _admin(app)[-1]
