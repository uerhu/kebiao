# -*- coding: utf-8 -*-
"""核心解析与合并逻辑的最小回归测试。

运行：python3 -m unittest discover -s tests
"""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402
import schools  # noqa: E402


class SchoolProfileTest(unittest.TestCase):
    def test_custom_school_keeps_platform_and_periods(self):
        profile = schools.clean_profile({
            "id": "demo", "school": "示例大学", "campus": "主校区",
            "platform": "xk.example.edu.cn", "system": "qingguo",
            "loginApp": "今日校园", "weeks": 16,
            "periods": [
                {"n": 2, "start": "10:00", "end": "10:45", "unit": "第二单元"},
                {"n": 1, "start": "08:00", "end": "08:45", "unit": "第一单元"},
            ],
            "termStarts": {"2026-2027学年第二学期": "2027-02-20"},
        })
        self.assertEqual(profile["school"], "示例大学")
        self.assertEqual(profile["platform"], "https://xk.example.edu.cn")
        self.assertEqual([p["n"] for p in profile["periods"]], [1, 2])
        self.assertEqual(profile["periods"][0]["start"], "08:00")
        self.assertEqual(profile["weeks"], 16)
        self.assertEqual(profile["termStarts"]["2026-2027学年第二学期"], "2027-02-20")

    def test_generic_school_can_leave_platform_blank(self):
        profile = schools.clean_profile({
            "school": "另一所大学", "system": "generic", "platform": "",
        })
        self.assertEqual(profile["platform"], "")
        self.assertEqual(profile["system"], "generic")

    def test_bad_periods_fall_back(self):
        profile = schools.clean_profile({
            "school": "坏数据", "periods": [{"n": 1, "start": "25:00", "end": "x"}],
        })
        self.assertTrue(profile["periods"])
        self.assertTrue(all(p["start"] < p["end"] for p in profile["periods"]))

    def test_backup_restores_school_profile(self):
        profile = schools.clean_profile({"school": "备份大学", "system": "generic"})
        state = {
            "semester": {"name": "测试学期", "start": "2027-02-22", "weeks": 18},
            "settings": {"school": profile, "ics": {"reminderMinutes": 5}},
            "courses": [server.normalize_course({"name": "课", "status": "confirmed"})],
        }
        backup = server.build_backup(state)
        self.assertEqual(backup["settings"]["school"]["school"], "备份大学")
        target = {
            "semester": {"name": "旧学期", "start": "2026-09-01", "weeks": 18},
            "settings": server.default_settings(),
            "courses": [],
        }
        with mock.patch.object(server, "save_state"):
            server.restore_backup(target, backup, "replace")
        self.assertEqual(target["settings"]["school"]["school"], "备份大学")
        self.assertEqual(target["settings"]["ics"]["reminderMinutes"], 5)


class SemesterTest(unittest.TestCase):
    def test_default_term_follows_calendar(self):
        fall = server.guess_semester(server.datetime.date(2026, 12, 10))
        self.assertEqual(fall["name"], "2026-2027学年第一学期")
        self.assertEqual(fall["start"], "2026-08-31")
        spring = server.guess_semester(server.datetime.date(2027, 3, 1))
        self.assertEqual(spring["name"], "2026-2027学年第二学期")
        self.assertEqual(spring["start"], "2027-02-22")


class WeekParsingTest(unittest.TestCase):
    def test_ranges_and_bare_weeks(self):
        self.assertEqual(server.parse_weeks("1-3周"), [1, 2, 3])
        self.assertEqual(server.parse_weeks("1-6周(单)"), [1, 3, 5])
        self.assertEqual(server.parse_weeks("第4周"), [4])

    def test_does_not_treat_periods_as_weeks(self):
        self.assertEqual(server.parse_weeks("第3-4节"), [1])


class ImportParsingTest(unittest.TestCase):
    def test_tsv_with_header(self):
        text = "\n".join([
            "课程名称\t教师\t上课时间\t上课地点\t学分",
            "离散数学\t赵秀明\t1-18周 一(3-4节)\t友兰南B座109\t3",
        ])
        courses = server.parse_tsv(text)
        self.assertEqual(len(courses), 1)
        course = courses[0]
        self.assertEqual(course["name"], "离散数学")
        self.assertEqual(course["teacher"], "赵秀明")
        self.assertEqual(course["slots"][0]["day"], 1)
        self.assertEqual(course["slots"][0]["from"], 3)
        self.assertEqual(course["slots"][0]["to"], 4)

    def test_report_keeps_room_per_slot(self):
        html = (
            "<table><tr><th>课程</th><th>任课教师</th><th>上课时间地点</th></tr>"
            "<tr><td>[01000002]高等数学A（二）</td><td>张明</td>"
            "<td>1-18周 一[1-2] 友兰北B座106(90)；"
            "1-18周 二[12-13] 友兰南C座403(90)</td></tr></table>"
        )
        courses = server.parse_report_courses(html)
        self.assertEqual(len(courses), 1)
        course = courses[0]
        self.assertEqual(course["location"], "友兰北B座106 / 友兰南C座403")
        rooms = {slot["day"]: slot["location"] for slot in course["slots"]}
        self.assertEqual(rooms[1], "友兰北B座106")
        self.assertEqual(rooms[2], "友兰南C座403")

    def test_trailing_room_is_not_a_weekday(self):
        slots, _ = server.parse_time_place(
            "1-18周 一[1-2] 二[3-4] 友兰南B座204(120)")
        self.assertEqual([s["room"] for s in slots],
                         ["友兰南B座204", "友兰南B座204"])

    def test_clean_location_drops_capacity(self):
        self.assertEqual(server.clean_location("友兰南C座305(60)"), "友兰南C座305")
        self.assertEqual(server.clean_location("九章北B座301（120）"), "九章北B座301")


class SlotLocationTest(unittest.TestCase):
    def test_normalize_keeps_slot_location(self):
        course = server.normalize_course({
            "name": "高等数学A（二）", "location": "A / B",
            "slots": [
                {"day": 1, "from": 1, "to": 2, "weeks": [1], "location": "A"},
                {"day": 2, "from": 3, "to": 4, "weeks": [1], "location": "B(60)"},
            ],
        })
        self.assertEqual(course["slots"][0]["location"], "A")
        self.assertEqual(course["slots"][1]["location"], "B")


class MergeTest(unittest.TestCase):
    def test_same_name_and_code_is_one_course(self):
        state = {"courses": [server.normalize_course({
            "name": "学术英语", "code": "00200058", "teacher": "旧教师",
            "status": "pending",
        })]}
        incoming = server.normalize_course({
            "name": "学术英语", "code": "00200058", "teacher": "新教师",
            "status": "confirmed", "location": "友兰南C座305",
            "slots": [{"day": 2, "from": 1, "to": 2, "weeks": [1, 2]}],
        })
        server.merge_courses(state, [incoming])
        self.assertEqual(len(state["courses"]), 1)
        course = state["courses"][0]
        self.assertEqual(course["status"], "confirmed")
        self.assertEqual(course["teacher"], "新教师")
        self.assertEqual(course["location"], "友兰南C座305")

    def test_switch_section_replaces_teacher_and_slots(self):
        state = {"courses": [server.normalize_course({
            "name": "高等数学A（二）", "code": "01000002", "teacher": "路寒",
            "classno": "000658-002", "status": "confirmed",
            "slots": [{"day": 5, "from": 7, "to": 8, "weeks": [1, 2]}],
        })]}
        incoming = server.normalize_course({
            "name": "高等数学A（二）", "code": "01000002", "teacher": "侯仕金",
            "classno": "000658-005", "status": "confirmed",
            "slots": [{"day": 4, "from": 3, "to": 4, "weeks": [1, 2]}],
        })
        server.merge_courses(state, [incoming])
        course = state["courses"][0]
        self.assertEqual(course["teacher"], "侯仕金")
        self.assertEqual(course["classno"], "000658-005")
        self.assertEqual([(s["day"], s["from"], s["to"]) for s in course["slots"]],
                         [(4, 3, 4)])

    def test_same_section_keeps_combined_teachers(self):
        state = {"courses": [server.normalize_course({
            "name": "国家安全教育", "code": "test", "teacher": "文晶、贾培艳",
            "classno": "001", "status": "confirmed",
        })]}
        incoming = server.normalize_course({
            "name": "国家安全教育", "code": "test", "teacher": "文晶",
            "classno": "001", "status": "confirmed",
        })
        server.merge_courses(state, [incoming])
        self.assertEqual(state["courses"][0]["teacher"], "文晶、贾培艳")

    def test_generic_type_is_not_overwritten_by_specific_one(self):
        state = {"courses": [server.normalize_course({
            "name": "高等数学A（二）", "code": "01000002", "type": "初修",
            "status": "confirmed",
        })]}
        incoming = server.normalize_course({
            "name": "高等数学A（二）", "code": "01000002",
            "type": "通识课程-学科通识课/必修课", "status": "confirmed",
        })
        server.merge_courses(state, [incoming])
        self.assertEqual(state["courses"][0]["type"], "通识课程-学科通识课/必修课")


class IcsTest(unittest.TestCase):
    def make_state(self):
        return {
            "semester": {"name": "测试学期", "start": "2027-02-22", "weeks": 18},
            "courses": [
                server.normalize_course({
                    "id": "a1", "name": "已选课", "status": "confirmed",
                    "slots": [{"day": 1, "from": 1, "to": 2, "weeks": [1]}],
                }),
                server.normalize_course({
                    "id": "b2", "name": "待选课", "status": "pending",
                    "slots": [{"day": 2, "from": 3, "to": 4, "weeks": [1]}],
                }),
                server.normalize_course({
                    "id": "c3", "name": "未选中课", "status": "missed",
                    "slots": [{"day": 3, "from": 5, "to": 6, "weeks": [1]}],
                }),
            ],
        }

    def test_status_and_hidden_courses(self):
        ics = server.build_ics(self.make_state())
        self.assertIn("SUMMARY:已选课", ics)
        self.assertIn("STATUS:CONFIRMED", ics)
        self.assertIn("SUMMARY:待选课", ics)
        self.assertIn("STATUS:TENTATIVE", ics)
        self.assertNotIn("未选中课", ics)

    def test_only_confirmed(self):
        ics = server.build_ics(self.make_state(), only_confirmed=True)
        self.assertIn("SUMMARY:已选课", ics)
        self.assertNotIn("待选课", ics)

    def test_slot_location_overrides_course_location(self):
        state = self.make_state()
        state["courses"][0]["location"] = "A / B"
        state["courses"][0]["slots"][0]["location"] = "B"
        ics = server.build_ics(state)
        self.assertIn("LOCATION:B", ics)
        self.assertNotIn("LOCATION:A / B", ics)


class SettingsTest(unittest.TestCase):
    def test_clean_settings_clamps_and_falls_back(self):
        cleaned = server.clean_settings({"ics": {
            "calendarName": "  我的课表  ",
            "reminderMinutes": -5,
            "reminderText": "提醒" * 100,
            "onlyConfirmed": 1,
        }})
        self.assertEqual(cleaned["ics"]["calendarName"], "我的课表")
        self.assertEqual(cleaned["ics"]["reminderMinutes"], 0)
        self.assertEqual(len(cleaned["ics"]["reminderText"]), 60)
        self.assertTrue(cleaned["ics"]["onlyConfirmed"])
        fallback = server.clean_settings("not a dict")
        self.assertEqual(fallback["ics"]["reminderMinutes"], 10)
        self.assertFalse(fallback["ics"]["onlyConfirmed"])

    def make_state(self, **ics):
        return {
            "semester": {"name": "测试学期", "start": "2027-02-22", "weeks": 18},
            "settings": {"ics": ics},
            "courses": [
                server.normalize_course({
                    "id": "a1", "name": "已选课", "status": "confirmed",
                    "slots": [{"day": 1, "from": 1, "to": 2, "weeks": [1]}],
                }),
                server.normalize_course({
                    "id": "b2", "name": "待选课", "status": "pending",
                    "slots": [{"day": 2, "from": 3, "to": 4, "weeks": [1]}],
                }),
            ],
        }

    def test_custom_alarm_and_calendar_name(self):
        ics = server.build_ics(self.make_state(
            calendarName="我的课表", reminderMinutes=15, reminderText="快上课了"))
        self.assertIn("X-WR-CALNAME:我的课表", ics)
        self.assertIn("TRIGGER:-PT15M", ics)
        self.assertIn("DESCRIPTION:快上课了：已选课", ics)

    def test_no_alarm_when_zero(self):
        ics = server.build_ics(self.make_state(reminderMinutes=0))
        self.assertNotIn("BEGIN:VALARM", ics)

    def test_only_confirmed_can_come_from_settings(self):
        ics = server.build_ics(self.make_state(onlyConfirmed=True))
        self.assertIn("SUMMARY:已选课", ics)
        self.assertNotIn("待选课", ics)

    def test_custom_school_periods_are_used_by_ics(self):
        state = self.make_state()
        state["settings"]["school"] = schools.clean_profile({
            "school": "示例大学", "campus": "主校区",
            "periods": [
                {"n": 1, "start": "08:00", "end": "08:45"},
                {"n": 2, "start": "08:55", "end": "09:40"},
                {"n": 3, "start": "10:00", "end": "10:45"},
                {"n": 4, "start": "10:55", "end": "11:40"},
            ],
        })
        state["courses"][0]["slots"] = [
            {"day": 1, "from": 3, "to": 4, "weeks": [1]}]
        ics = server.build_ics(state)
        self.assertIn("DTSTART;TZID=Asia/Shanghai:20270222T100000", ics)
        self.assertIn("DTEND;TZID=Asia/Shanghai:20270222T114000", ics)
        self.assertIn("PRODID:-//kebiao//示例大学 主校区//CN", ics)


if __name__ == "__main__":
    unittest.main()
