import os
import tempfile
import uuid
from pathlib import Path
from datetime import datetime
from app.services.hasher import compute_file_hash
from app.services.planner import plan_intake_batch
from app.services.pipeline import IntakePipeline
from app.database import init_db, get_db

def test_pipeline_normal_success_and_card_clearance():
    init_db()
    with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as tgt_dir:
        src = Path(src_dir)
        tgt = Path(tgt_dir)

        # 准备两个源文件
        f1 = src / "IMG_0001.JPG"
        f1.write_bytes(b"image_content_1234567890")
        f2 = src / "VID_0001.MP4"
        f2.write_bytes(b"video_content_9876543210")

        # 规划
        plan = plan_intake_batch(source_dir=str(src), target_dir=str(tgt), template="{OriginalName}")
        batch_id = f"test_batch_{uuid.uuid4().hex[:6]}"
        now_str = datetime.now().isoformat()

        with get_db() as conn:
            conn.execute("""
                INSERT INTO batches (id, created_at, source_dir, target_dir, rule_template, status)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (batch_id, now_str, str(src), str(tgt), "{OriginalName}", "PLANNING"))

            for item in plan["items"]:
                conn.execute("""
                    INSERT INTO batch_items (
                        batch_id, source_path, target_path, relative_target_path,
                        file_hash, file_size, action, status, source_hash
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    batch_id, item["source_path"], item["target_path"], item["relative_target_path"],
                    item["file_hash"], item["file_size"], item["action"], item["status"], item["file_hash"]
                ))

        # 执行管道
        pipeline = IntakePipeline(batch_id=batch_id)
        result = pipeline.execute()
        print("\nPIPELINE EXECUTE RESULT:", result)

        # 验证结果
        assert result["status"] == "COMPLETED"
        assert result["success_count"] == 2

        assert result["fail_count"] == 0
        # 核心：必须且仅当 100% 验证成功，才签发 safe_to_format
        assert result["safe_to_format"] is True

        # 验证目标文件真实存在且内容哈希对账完全一致
        tgt_f1 = tgt / "IMG_0001.JPG"
        tgt_f2 = tgt / "VID_0001.MP4"
        assert tgt_f1.exists()
        assert tgt_f2.exists()
        assert compute_file_hash(str(tgt_f1)) == compute_file_hash(str(f1))
        assert compute_file_hash(str(tgt_f2)) == compute_file_hash(str(f2))

        # 验证源文件完好无损（绝对未被删除）
        assert f1.exists()
        assert f2.exists()

        # 验证历史 Ledger 记录成功写入
        with get_db() as conn:
            ledger_rows = conn.execute("SELECT * FROM ledger WHERE batch_id = ?", (batch_id,)).fetchall()
            assert len(ledger_rows) == 2
            assert all(r["verify_status"].startswith("VERIFIED") for r in ledger_rows)

def test_pipeline_hash_mismatch_blocks_clearance(monkeypatch):
    """模拟后置校验发现目标写入损坏/Hash不匹配，必须阻断清卡许可"""
    init_db()
    with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as tgt_dir:
        src = Path(src_dir)
        tgt = Path(tgt_dir)

        f1 = src / "CORRUPT_TEST.JPG"
        f1.write_bytes(b"original_healthy_data")

        plan = plan_intake_batch(source_dir=str(src), target_dir=str(tgt), template="{OriginalName}")
        batch_id = f"test_corrupt_{uuid.uuid4().hex[:6]}"
        now_str = datetime.now().isoformat()

        with get_db() as conn:
            conn.execute("""
                INSERT INTO batches (id, created_at, source_dir, target_dir, rule_template, status)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (batch_id, now_str, str(src), str(tgt), "{OriginalName}", "PLANNING"))

            item = plan["items"][0]
            # 故意将登记的源哈希写成假哈希，以模拟后置对账不一致
            fake_hash = "0000000000000000000000000000000000000000000000000000000000000000"
            conn.execute("""
                INSERT INTO batch_items (
                    batch_id, source_path, target_path, relative_target_path,
                    file_hash, file_size, action, status, source_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                batch_id, item["source_path"], item["target_path"], item["relative_target_path"],
                item["file_hash"], item["file_size"], item["action"], item["status"], fake_hash
            ))

        pipeline = IntakePipeline(batch_id=batch_id)
        result = pipeline.execute()

        # 核心断言：出现校验失败，绝不能签发清卡许可！
        assert result["fail_count"] == 1
        assert result["safe_to_format"] is False
        assert result["status"] == "FAILED"
        assert len(result["errors"]) > 0
        assert "校验失败" in result["errors"][0] or "完整性" in result["errors"][0]

def test_pipeline_interruption():
    """模拟传输被用户取消/中断"""
    init_db()
    with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as tgt_dir:
        src = Path(src_dir)
        tgt = Path(tgt_dir)

        f1 = src / "INTERRUPT.MP4"
        f1.write_bytes(b"large_chunk_of_data" * 1000)

        plan = plan_intake_batch(source_dir=str(src), target_dir=str(tgt), template="{OriginalName}")
        batch_id = f"test_interrupt_{uuid.uuid4().hex[:6]}"
        now_str = datetime.now().isoformat()

        with get_db() as conn:
            conn.execute("""
                INSERT INTO batches (id, created_at, source_dir, target_dir, rule_template, status)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (batch_id, now_str, str(src), str(tgt), "{OriginalName}", "PLANNING"))

            item = plan["items"][0]
            conn.execute("""
                INSERT INTO batch_items (
                    batch_id, source_path, target_path, relative_target_path,
                    file_hash, file_size, action, status, source_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                batch_id, item["source_path"], item["target_path"], item["relative_target_path"],
                item["file_hash"], item["file_size"], item["action"], item["status"], item["file_hash"]
            ))

        # 启动即取消
        pipeline = IntakePipeline(batch_id=batch_id, cancel_check=lambda: True)
        result = pipeline.execute()

        assert result["status"] == "INTERRUPTED"
        assert result["safe_to_format"] is False

def test_pipeline_collision_safe_rename():
    """测试同名不同内容时，安全隔离写入新文件，老文件完好且不覆盖"""
    init_db()
    with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as tgt_dir:
        src = Path(src_dir)
        tgt = Path(tgt_dir)

        # 源文件
        src_file = src / "IMG_9999.JPG"
        src_file.write_bytes(b"new_image_data_2026")

        # 目标原本就有一个同名但内容不同的文件
        tgt_existing = tgt / "IMG_9999.JPG"
        tgt_existing.write_bytes(b"old_existing_data_2025")

        plan = plan_intake_batch(source_dir=str(src), target_dir=str(tgt), template="{OriginalName}")
        item = plan["items"][0]
        assert item["action"] == "RESOLVE_CONFLICT"

        batch_id = f"test_col_{uuid.uuid4().hex[:6]}"
        now_str = datetime.now().isoformat()

        with get_db() as conn:
            conn.execute("""
                INSERT INTO batches (id, created_at, source_dir, target_dir, rule_template, status)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (batch_id, now_str, str(src), str(tgt), "{OriginalName}", "PLANNING"))

            conn.execute("""
                INSERT INTO batch_items (
                    batch_id, source_path, target_path, relative_target_path,
                    file_hash, file_size, action, status, source_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                batch_id, item["source_path"], item["target_path"], item["relative_target_path"],
                item["file_hash"], item["file_size"], item["action"], item["status"], item["file_hash"]
            ))

        pipeline = IntakePipeline(batch_id=batch_id)
        res = pipeline.execute()

        assert res["status"] == "COMPLETED"
        assert res["safe_to_format"] is True

        # 验证原有文件内容未被破坏
        assert tgt_existing.read_bytes() == b"old_existing_data_2025"
        # 验证新文件以重命名方式安全存入
        new_written = Path(item["target_path"])
        assert new_written.exists()
        assert new_written.read_bytes() == b"new_image_data_2026"
        assert new_written.name != "IMG_9999.JPG"

def test_pipeline_missing_source_file():
    """测试在入库过程中源文件被拔掉/丢失的场景"""
    init_db()
    with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as tgt_dir:
        src = Path(src_dir)
        tgt = Path(tgt_dir)

        src_file = src / "PULL_TEST.MP4"
        src_file.write_bytes(b"video_data")

        plan = plan_intake_batch(source_dir=str(src), target_dir=str(tgt), template="{OriginalName}")
        item = plan["items"][0]

        # 模拟源文件被拔卡消失
        src_file.unlink()

        batch_id = f"test_pull_{uuid.uuid4().hex[:6]}"
        now_str = datetime.now().isoformat()

        with get_db() as conn:
            conn.execute("""
                INSERT INTO batches (id, created_at, source_dir, target_dir, rule_template, status)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (batch_id, now_str, str(src), str(tgt), "{OriginalName}", "PLANNING"))

            conn.execute("""
                INSERT INTO batch_items (
                    batch_id, source_path, target_path, relative_target_path,
                    file_hash, file_size, action, status, source_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                batch_id, item["source_path"], item["target_path"], item["relative_target_path"],
                item["file_hash"], item["file_size"], item["action"], item["status"], item["file_hash"]
            ))

        pipeline = IntakePipeline(batch_id=batch_id)
        res = pipeline.execute()

        # 必须失败且绝不给清卡
        assert res["safe_to_format"] is False
        assert res["fail_count"] == 1
        assert res["status"] == "FAILED"

def test_pipeline_large_file_streaming_hash_and_quick_scan():
    """测试 10MB 大文件在规划期免全量读卡（快速指纹），并在入库期流式边拷边算哈希且成功后置对账"""
    init_db()
    with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as tgt_dir:
        src = Path(src_dir)
        tgt = Path(tgt_dir)

        # 构造一个 10MB 的大视频文件 (大于 8MB 阈值)
        large_video = src / "DJI_LARGE_0001.MP4"
        chunk_1mb = b"X" * (1024 * 1024)
        with open(large_video, "wb") as f:
            for _ in range(10):
                f.write(chunk_1mb)

        # 1. 扫描规划：验证大文件免全量读卡，file_hash 为 None，quick_fingerprint 存在
        plan = plan_intake_batch(source_dir=str(src), target_dir=str(tgt), template="{OriginalName}")
        assert len(plan["items"]) == 1
        item = plan["items"][0]
        assert item["file_hash"] is None  # 扫描阶段绝不全量读卡
        assert item["quick_fingerprint"] is not None
        assert item["quick_fingerprint"].startswith("qfp_")
        assert item["action"] == "COPY"

        # 2. 模拟登记到数据库（file_hash / source_hash 为 None）
        batch_id = f"test_large_{uuid.uuid4().hex[:6]}"
        now_str = datetime.now().isoformat()
        with get_db() as conn:
            conn.execute("""
                INSERT INTO batches (id, created_at, source_dir, target_dir, rule_template, status)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (batch_id, now_str, str(src), str(tgt), "{OriginalName}", "PLANNING"))

            conn.execute("""
                INSERT INTO batch_items (
                    batch_id, source_path, target_path, relative_target_path,
                    file_hash, file_size, action, status, source_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                batch_id, item["source_path"], item["target_path"], item["relative_target_path"],
                item["file_hash"], item["file_size"], item["action"], item["status"], item["file_hash"]
            ))

        # 3. 执行入库管道：流式边写边算哈希
        pipeline = IntakePipeline(batch_id=batch_id)
        res = pipeline.execute()

        assert res["status"] == "COMPLETED"
        assert res["success_count"] == 1
        assert res["fail_count"] == 0
        assert res["safe_to_format"] is True

        # 4. 验证目标文件落地且哈希与源完全一致
        tgt_file = tgt / "DJI_LARGE_0001.MP4"
        assert tgt_file.exists()
        real_src_hash = compute_file_hash(str(large_video))
        real_tgt_hash = compute_file_hash(str(tgt_file))
        assert real_src_hash == real_tgt_hash

        # 5. 验证 ledger 中的记录已回填完整的正式哈希
        with get_db() as conn:
            ledger_row = conn.execute("SELECT * FROM ledger WHERE batch_id = ?", (batch_id,)).fetchone()
            assert ledger_row is not None
            assert ledger_row["file_hash"] == real_src_hash
            assert ledger_row["verify_status"].startswith("VERIFIED")
