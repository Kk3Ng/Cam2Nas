import os
import tempfile
from pathlib import Path
from datetime import datetime
from app.services.planner import render_target_relative_path, plan_intake_batch
from app.services.hasher import compute_file_hash
from app.database import init_db, get_db

def test_render_target_relative_path():
    shot_time = datetime(2026, 9, 10, 15, 30, 0)
    rel = render_target_relative_path(
        template="{YYYY}/{YYYY-MM-DD}/{Event}/{Device}",
        shot_time=shot_time,
        event_name="XinjiangTrip",
        device_name="Sony A7M4",
        original_name="DSC_0001.ARW"
    )
    assert rel == "2026/2026-09-10/XinjiangTrip/Sony A7M4/DSC_0001.ARW"

def test_planner_duplicate_and_collision_detection():
    init_db()
    with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as tgt_dir:
        src = Path(src_dir)
        tgt = Path(tgt_dir)

        # 1. 构造一个普通文件
        f1 = src / "photo1.jpg"
        f1.write_bytes(b"content_photo_1")

        # 2. 构造一个同名但不同内容的目标文件 (冲突场景!)
        # 目标路径预测是: tgt / 2026 / ... / photo2.jpg
        f2_src = src / "photo2.jpg"
        f2_src.write_bytes(b"content_photo_2_new_version")

        # 提前在目标建立同名但旧内容的文件
        # 模板: {OriginalName}
        f2_tgt = tgt / "photo2.jpg"
        f2_tgt.write_bytes(b"content_photo_2_existing_old_version")

        # 3. 构造一个目标已存在且内容完全相同的文件 (重复跳过场景)
        f3_src = src / "photo3.jpg"
        f3_src.write_bytes(b"content_photo_3_identical")
        f3_tgt = tgt / "photo3.jpg"
        f3_tgt.write_bytes(b"content_photo_3_identical")

        # 执行规划
        plan = plan_intake_batch(
            source_dir=str(src),
            target_dir=str(tgt),
            template="{OriginalName}" # 简化测试模板
        )

        items_by_name = {Path(it["source_path"]).name: it for it in plan["items"]}

        # 验证 photo1: 正常 COPY
        assert items_by_name["photo1.jpg"]["action"] == "COPY"

        # 验证 photo2: 冲突保护 RESOLVE_CONFLICT，绝不覆盖，且目标路径被重命名
        assert items_by_name["photo2.jpg"]["action"] == "RESOLVE_CONFLICT"
        assert "collision" in items_by_name["photo2.jpg"]["target_path"]
        assert Path(items_by_name["photo2.jpg"]["target_path"]).name != "photo2.jpg"

        # 验证 photo3: 相同内容跳过 SKIP_DUPLICATE
        assert items_by_name["photo3.jpg"]["action"] == "SKIP_DUPLICATE"

def test_planner_multi_day_itinerary():
    """测试多天拍摄素材聚类识别，以及每日独立填写事件名称功能"""
    init_db()
    with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as tgt_dir:
        src = Path(src_dir)
        tgt = Path(tgt_dir)

        # 构造三天拍摄的文件 (利用文件名时间解析)
        f1 = src / "IMG_20260810_100000.JPG"
        f1.write_bytes(b"day1_data")
        f2 = src / "IMG_20260811_120000.JPG"
        f2.write_bytes(b"day2_data")
        f3 = src / "IMG_20260812_140000.JPG"
        f3.write_bytes(b"day3_data")

        # 每日自定义事件名
        date_events = {
            "2026-08-10": "成都集合",
            "2026-08-11": "折多山大雪"
            # 2026-08-12 故意留空，测试自动回退
        }

        plan = plan_intake_batch(
            source_dir=str(src),
            target_dir=str(tgt),
            template="{YYYY}/{YYYY-MM-DD}_{Event}/{Device}/{OriginalName}",
            event_name="川西大环线",
            device_override="Sony A7M4",
            date_events=date_events
        )

        # 1. 验证 daily_breakdown 聚类成功，识别出 3 天
        daily = plan["daily_breakdown"]
        assert len(daily) == 3
        assert [d["date"] for d in daily] == ["2026-08-10", "2026-08-11", "2026-08-12"]

        # 2. 验证各个文件的专属目标路径
        items_by_name = {Path(it["source_path"]).name: it for it in plan["items"]}

        # Day 1: 成都集合
        assert "2026-08-10_成都集合" in items_by_name["IMG_20260810_100000.JPG"]["relative_target_path"]
        assert "Sony A7M4" in items_by_name["IMG_20260810_100000.JPG"]["relative_target_path"]

        # Day 2: 折多山大雪
        assert "2026-08-11_折多山大雪" in items_by_name["IMG_20260811_120000.JPG"]["relative_target_path"]

        # Day 3: 未填专属，自动回退使用全局大事件名 "川西大环线"
        assert "2026-08-12_川西大环线" in items_by_name["IMG_20260812_140000.JPG"]["relative_target_path"]


def test_planner_target_tree_and_item_split_and_exclusion():
    """测试单文件拆分/独立事件重命名 (如8.20白天风光 vs 晚上修电脑) 与手动剔除 (排除暂不导入)"""
    init_db()
    with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as tgt_dir:
        src = Path(src_dir)
        tgt = Path(tgt_dir)

        # 8月20日拍摄的素材
        f_landscape = src / "IMG_20260820_100000.JPG" # 白天风光
        f_landscape.write_bytes(b"landscape_photo")

        f_pc_repair = src / "VID_20260820_200000.MP4" # 晚上修电脑
        f_pc_repair.write_bytes(b"pc_repair_video")

        f_blurry_junk = src / "IMG_20260820_220000.JPG" # 废片想要剔除
        f_blurry_junk.write_bytes(b"blurry_junk_photo")

        # 定制覆盖项
        item_overrides = {
            str(f_pc_repair.resolve()): {
                "custom_event": "8.20修电脑",
                "excluded": False
            },
            str(f_blurry_junk.resolve()): {
                "excluded": True
            }
        }

        plan = plan_intake_batch(
            source_dir=str(src),
            target_dir=str(tgt),
            template="{YYYY}/{YYYY-MM-DD}_{Event}/{Device}/{OriginalName}",
            event_name="新疆自驾",
            device_override="Sony A7M4",
            item_overrides=item_overrides
        )

        items_by_name = {Path(it["source_path"]).name: it for it in plan["items"]}

        # 1. 白天风光：走默认事件 "新疆自驾"
        assert items_by_name["IMG_20260820_100000.JPG"]["action"] == "COPY"
        assert "2026-08-20_新疆自驾" in items_by_name["IMG_20260820_100000.JPG"]["relative_target_path"]

        # 2. 晚上修电脑：独立拆分到 "8.20修电脑"
        assert items_by_name["VID_20260820_200000.MP4"]["action"] == "COPY"
        assert items_by_name["VID_20260820_200000.MP4"]["custom_event"] == "8.20修电脑"
        assert "2026-08-20_8.20修电脑" in items_by_name["VID_20260820_200000.MP4"]["relative_target_path"]

        # 3. 废片：已被排除，不计划写入 NAS
        assert items_by_name["IMG_20260820_220000.JPG"]["action"] == "EXCLUDED"
        assert items_by_name["IMG_20260820_220000.JPG"]["status"] == "SKIPPED"
        assert items_by_name["IMG_20260820_220000.JPG"]["is_excluded"] is True

        # 4. 验证 target_tree 目标目录树结构
        tree = plan["target_tree"]
        folder_paths = [group["folder_path"] for group in tree]

        # 应有风光目录、修电脑独立目录、排除组
        assert any("2026-08-20_新疆自驾" in fp for fp in folder_paths)
        assert any("2026-08-20_8.20修电脑" in fp for fp in folder_paths)
        assert any("[已排除 / 暂不导入本次]" in fp for fp in folder_paths)
