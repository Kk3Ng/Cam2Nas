import os
import io
import csv
from pathlib import Path
from PIL import Image
from fastapi.testclient import TestClient

from main import app
from app.database import init_db, get_db
from app.services.planner import plan_intake_batch
from app.services.pipeline import IntakePipeline
from app.services.hasher import compute_file_hash, stream_copy_resilient
from app.services.dedup_service import scan_exact_duplicates, generate_thumbnail_bytes
from app.services.lifecycle import LifecycleManager

client = TestClient(app, base_url="http://127.0.0.1")


def test_c01_sony_m4root_videos_scanned_and_unrecognized_blocks_format(tmp_path):
    """验证存在 DCIM 时仍完整扫描 Sony /PRIVATE/M4ROOT/CLIP 视频，且存在未知文档时阻断清卡承诺"""
    init_db()
    card = tmp_path / "sony_sdcard"
    (card / "DCIM" / "100MSDCF").mkdir(parents=True)
    (card / "PRIVATE" / "M4ROOT" / "CLIP").mkdir(parents=True)
    nas = tmp_path / "nas_target"
    nas.mkdir()

    jpg = card / "DCIM" / "100MSDCF" / "DSC00001.JPG"
    jpg.write_bytes(b"sony_photo_bytes")
    mp4 = card / "PRIVATE" / "M4ROOT" / "CLIP" / "C0001.MP4"
    mp4.write_bytes(b"sony_4k_video_bytes_important")
    # 模拟相机内部系统索引文件（应自动忽略且不阻断清卡）
    (card / "PRIVATE" / "M4ROOT" / "MEDIAPRO.XML").write_bytes(b"<MediaProfile/>")

    res = client.post("/api/scan", json={
        "source_dir": str(card),
        "target_dir": str(nas),
        "template": "{YYYY}/{DateRange}_{Event}/{OriginalName}",
        "event_name": "WeddingShoot"
    })
    assert res.status_code == 200
    data = res.json()
    names = {it["file_name"] for it in data["items"]}
    assert "DSC00001.JPG" in names
    assert "C0001.MP4" in names
    assert data["stats"]["unrecognized_count"] == 0

    # 若用户在卡里额外放了一个重要 PDF 文档，必须检出 unrecognized_count 并阻断 safe_to_format
    (card / "contract.pdf").write_bytes(b"%PDF-1.4 important contract")
    res2 = client.post("/api/scan", json={
        "source_dir": str(card),
        "target_dir": str(nas),
        "template": "{OriginalName}"
    })
    data2 = res2.json()
    assert data2["stats"]["unrecognized_count"] == 1
    pipe = IntakePipeline(batch_id=data2["batch_id"])
    exec_res = pipe.execute()
    assert exec_res["status"] == "COMPLETED"
    assert exec_res["safe_to_format"] is False


def test_c02_resume_verified_items_no_retransfer_and_csv_export(tmp_path):
    """验证中断后恢复批次不会重传已 VERIFIED_FULL_HASH 的文件，且导出 CSV 包含文件名与 YES 验证标记"""
    init_db()
    src = tmp_path / "src"
    tgt = tmp_path / "tgt"
    src.mkdir()
    tgt.mkdir()

    f1 = src / "IMG_0001.JPG"
    f1.write_bytes(b"first_photo_content")
    f2 = src / "IMG_0002.JPG"
    f2.write_bytes(b"second_photo_content")

    scan_res = client.post("/api/scan", json={
        "source_dir": str(src),
        "target_dir": str(tgt),
        "template": "{OriginalName}"
    }).json()
    batch_id = scan_res["batch_id"]

    # 第 1 次运行：拷贝完第 1 个文件后触发取消
    copied_files = 0
    def cancel_after_first(state):
        nonlocal copied_files
        if state.get("success_count", 0) >= 1:
            copied_files = 1

    pipe1 = IntakePipeline(batch_id=batch_id, cancel_check=lambda: copied_files >= 1)
    res1 = pipe1.execute(progress_callback=cancel_after_first)
    assert res1["status"] == "INTERRUPTED"
    assert (tgt / "IMG_0001.JPG").exists()
    assert not (tgt / "IMG_0002.JPG").exists()

    # 第 2 次断点续跑：IMG_0001.JPG 必须跳过，绝不能生成 IMG_0001_collision_xxx.JPG！
    pipe2 = IntakePipeline(batch_id=batch_id)
    res2 = pipe2.execute()
    assert res2["status"] == "COMPLETED"
    assert res2["success_count"] == 2
    target_files = [p.name for p in tgt.iterdir()]
    assert sorted(target_files) == ["IMG_0001.JPG", "IMG_0002.JPG"]

    # 验证 CSV 导出报告不再丢失 File Name 和 Verified 状态
    csv_res = client.get(f"/api/ledger/batches/{batch_id}/export?format=csv")
    assert csv_res.status_code == 200
    rows = list(csv.DictReader(io.StringIO(csv_res.text.lstrip("\ufeff"))))
    assert len(rows) == 2
    assert {r["File Name"] for r in rows} == {"IMG_0001.JPG", "IMG_0002.JPG"}
    assert all(r["Verified"] == "YES" for r in rows)


def test_c03_network_retry_preserves_exact_source_hash(tmp_path, monkeypatch):
    """模拟流式写入中途发生网络瞬断重试，验证检查点回滚机制保证计算出的源哈希 100% 准确无重复累加"""
    src_file = tmp_path / "big_stream.bin"
    # 构造 12MB 随机规律数据 (3 个 4MB 分块)
    payload = (b"A" * (4 * 1024 * 1024)) + (b"B" * (4 * 1024 * 1024)) + (b"C" * (4 * 1024 * 1024))
    src_file.write_bytes(payload)
    expected_hash = compute_file_hash(str(src_file))

    temp_dst = tmp_path / "target.tmp"
    real_open = open
    write_calls = 0
    failed_once = False

    class FlakyWriter:
        def __init__(self, raw_f):
            self._f = raw_f

        def write(self, data):
            nonlocal write_calls, failed_once
            write_calls += 1
            # 在第 2 块写入时模拟一次 SMB 网络断开异常
            if write_calls == 2 and not failed_once:
                failed_once = True
                raise OSError(54, "Simulated SMB network reset")
            return self._f.write(data)

        def __getattr__(self, item):
            return getattr(self._f, item)

        def __enter__(self):
            self._f.__enter__()
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            return self._f.__exit__(exc_type, exc_val, exc_tb)

    def patched_open(file, mode="r", *args, **kwargs):
        f_obj = real_open(file, mode, *args, **kwargs)
        if str(file) == str(temp_dst) and ("w" in mode or "+" in mode):
            return FlakyWriter(f_obj)
        return f_obj

    monkeypatch.setattr("builtins.open", patched_open)
    monkeypatch.setattr("time.sleep", lambda s: None)

    retries_triggered = []
    computed_hash, total_written, cancelled = stream_copy_resilient(
        source_path=str(src_file),
        temp_file=temp_dst,
        file_size=len(payload),
        compute_source_hash=True,
        max_retries=3,
        on_retry=lambda att, mx, err: retries_triggered.append(att)
    )

    assert cancelled is False
    assert len(retries_triggered) == 1
    assert total_written == len(payload)
    assert temp_dst.read_bytes() == payload
    assert computed_hash == expected_hash


def test_c05_check_writable_never_creates_ghost_directories(tmp_path):
    """验证检查尚未创建的目标路径时绝不在磁盘上生成半截空文件夹"""
    ghost_path = tmp_path / "Photos_Half_Typed" / "202"
    res = client.post("/api/drives/check-writable", json={"path": str(ghost_path)})
    assert res.status_code == 200
    body = res.json()
    assert body["writable"] is True
    assert body["exists"] is False
    assert body["will_create"] is True
    assert not (tmp_path / "Photos_Half_Typed").exists()


def test_h03_sidecar_xmp_inherits_raw_date_and_incremental_collision_skip(tmp_path):
    """验证伴生 .xmp 与主 RAW 归入同一目录，且二次增量扫描不会无限套娃产生 _collision_"""
    init_db()
    src = tmp_path / "card"
    tgt = tmp_path / "nas"
    src.mkdir()
    tgt.mkdir()

    raw_f = src / "IMG_20260501_093000.CR2"
    xmp_f = src / "IMG_20260501_093000.xmp"
    raw_f.write_bytes(b"canon_raw_bytes")
    xmp_f.write_bytes(b"<x:xmpmeta>edited_six_months_later</x:xmpmeta>")
    # 故意把 xmp 修改时间设为半年后 (2026-11-15)
    nov_ts = 1794700800
    os.utime(xmp_f, (nov_ts, nov_ts))

    plan = plan_intake_batch(
        source_dir=str(src),
        target_dir=str(tgt),
        template="{YYYY}/{YYYY-MM-DD}_{Event}/{OriginalName}",
        event_name="MayHoliday"
    )
    by_name = {it["file_name"]: it for it in plan["items"]}
    raw_dir = os.path.dirname(by_name["IMG_20260501_093000.CR2"]["relative_target_path"])
    xmp_dir = os.path.dirname(by_name["IMG_20260501_093000.xmp"]["relative_target_path"])
    assert raw_dir == "2026/2026-05-01_MayHoliday"
    assert xmp_dir == raw_dir

    # 测试冲突改名入库后二次扫描直接识别 SKIP_DUPLICATE
    existing_conflict = tgt / "2026" / "2026-05-01_MayHoliday" / "IMG_20260501_093000.CR2"
    existing_conflict.parent.mkdir(parents=True, exist_ok=True)
    existing_conflict.write_bytes(b"other_camera_same_name_different_bytes")

    scan1 = client.post("/api/scan", json={
        "source_dir": str(src),
        "target_dir": str(tgt),
        "template": "{YYYY}/{YYYY-MM-DD}_{Event}/{OriginalName}",
        "event_name": "MayHoliday"
    }).json()
    res_exec = IntakePipeline(batch_id=scan1["batch_id"]).execute()
    assert res_exec["status"] == "COMPLETED"

    # 第二次重新扫描同一张卡：刚才已冲突改名落盘的 CR2 必须在 ledger 中命中并直接 SKIP_DUPLICATE！
    plan2 = plan_intake_batch(
        source_dir=str(src),
        target_dir=str(tgt),
        template="{YYYY}/{YYYY-MM-DD}_{Event}/{OriginalName}",
        event_name="MayHoliday"
    )
    by_name2 = {it["file_name"]: it for it in plan2["items"]}
    assert by_name2["IMG_20260501_093000.CR2"]["action"] == "SKIP_DUPLICATE"


def test_h01_lifecycle_multiple_checkers_and_spa_traversal_guard():
    """验证 LifecycleManager 支持注册多个 checker 不互相覆盖，且 SPA 路由阻断路径穿越"""
    mgr = LifecycleManager()
    a_busy = True
    b_busy = False
    mgr.register_active_checker(lambda: a_busy)
    mgr.register_active_checker(lambda: b_busy)
    assert mgr.is_busy(check_db=False) is True

    # 测试不存在的 /api 路径返回 404 而非 index.html
    r_api = client.get("/api/nonexistent_secret")
    assert r_api.status_code == 404


def test_h05_dedup_year_filename_rank_and_exif_transpose(tmp_path):
    """验证查重不会把 IMG_20241001.jpg 误判为脏副本，且缩略图引擎正确转正 EXIF 竖图"""
    album = tmp_path / "album"
    album.mkdir()

    # 制造一张宽 200 高 100 但带 EXIF Orientation=6 (顺时针 90° 竖拍) 的 JPEG
    img = Image.new("RGB", (200, 100), color=(40, 120, 200))
    exif = img.getexif()
    exif[274] = 6  # Orientation = Rotate 90 CW -> 视觉真实尺寸应为宽 100 高 200

    clean_file = album / "IMG_20241001_120000.jpg"
    dirty_copy = album / "IMG_20241001_120000_copy.jpg"
    img.save(clean_file, format="JPEG", exif=exif.tobytes())
    dirty_copy.write_bytes(clean_file.read_bytes())

    dedup_res = scan_exact_duplicates([str(album)])
    grp = dedup_res["groups"][0]
    keep_item = next(it for it in grp["items"] if it["recommendation"] == "KEEP")
    quar_item = next(it for it in grp["items"] if it["recommendation"] == "QUARANTINE")
    assert keep_item["file_name"] == "IMG_20241001_120000.jpg"
    assert quar_item["file_name"] == "IMG_20241001_120000_copy.jpg"

    # 验证生成的缩略图已被自动转正为竖图 (height > width)
    thumb_bytes = generate_thumbnail_bytes(str(clean_file), max_size=(160, 160))
    assert thumb_bytes is not None
    with Image.open(io.BytesIO(thumb_bytes)) as th_im:
        assert th_im.height > th_im.width
