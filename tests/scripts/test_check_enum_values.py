"""枚举文档值集门禁必须真的会红。

一个不会红的门禁比没有门禁更糟 —— 它报告"已检查",而漂移照旧合入。这些用例
把两个方向都钉住:文档缺代码里的值、文档多出代码没有的值;另外钉住"声明的
来源解析不到"和"没有机器来源就跳过"两条路径,最后用真实的 docs/reference/enums/
树兜底。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from check_enum_values import (
    check_anchors,
    doc_confirmed_values,
    load_anchors,
    load_constant_defs,
    load_constants,
    load_constraints,
    load_declarations,
    main,
    parse_in_values,
)

MODELS_SOURCE = """
class Widget(Base):
    __table_args__ = (
        CheckConstraint("kind IN ('daily', 'today')", name="ck_widget_kind"),
        CheckConstraint("rank IN (1, 2)", name="ck_widget_rank"),
        CheckConstraint("flag IN ('alpha')", name="ck_widget_flag"),
        CheckConstraint("size > 0", name="ck_widget_size"),
    )
"""

CONSTANTS_SOURCE = """
ACTIVE_STATE = "on"
ON_STATES = frozenset({ACTIVE_STATE})
OFF_STATES = frozenset({"off", "archived"})
"""


def build_doc(rows: str, *, source: str) -> str:
    return (
        "# widget.kind\n"
        "\n"
        "## 来源\n"
        f"{source}\n"
        "\n"
        "## 取值\n"
        "\n"
        "| 等级 | 值 | 含义 |\n"
        "| :---: | --- | --- |\n"
        f"{rows}"
    )


def write_tree(tmp_path: Path, doc_text: str) -> list[str]:
    """搭一份最小的文档/模型/常量树,返回 main() 的 argv。"""
    docs = tmp_path / "enums"
    models_dir = tmp_path / "models"
    docs.mkdir(parents=True)
    models_dir.mkdir(parents=True)
    (models_dir / "widget.py").write_text(MODELS_SOURCE, encoding="utf-8")
    constants_file = tmp_path / "constants.py"
    constants_file.write_text(CONSTANTS_SOURCE, encoding="utf-8")
    (docs / "widget-kind.md").write_text(doc_text, encoding="utf-8")
    return [str(docs), "--models-dir", str(models_dir), "--constants", str(constants_file)]


CONSTRAINT_SOURCE = "- DB constraint: `ck_widget_kind: kind IN ('daily', 'today')`"


def test_matching_value_set_passes(tmp_path: Path) -> None:
    doc = build_doc(
        "| ✅ | `daily` | 天级 |\n| ✅ | `today` | 实时 |\n",
        source=CONSTRAINT_SOURCE,
    )
    assert main(write_tree(tmp_path, doc)) == 0


def test_missing_code_value_fails(tmp_path: Path, capsys) -> None:
    doc = build_doc("| ✅ | `daily` | 天级 |\n", source=CONSTRAINT_SOURCE)
    assert main(write_tree(tmp_path, doc)) == 1
    out = capsys.readouterr().out
    assert "文档缺" in out
    assert "today" in out


def test_extra_doc_value_fails(tmp_path: Path, capsys) -> None:
    doc = build_doc(
        "| ✅ | `daily` | 天级 |\n"
        "| ✅ | `today` | 实时 |\n"
        "| ✅ | `monthly` | 月级 |\n",
        source=CONSTRAINT_SOURCE,
    )
    assert main(write_tree(tmp_path, doc)) == 1
    out = capsys.readouterr().out
    assert "文档多" in out
    assert "monthly" in out


def test_unknown_constraint_name_fails(tmp_path: Path, capsys) -> None:
    doc = build_doc(
        "| ✅ | `daily` | 天级 |\n",
        source="- DB constraint: `ck_widget_missing: kind IN ('daily')`",
    )
    assert main(write_tree(tmp_path, doc)) == 1
    out = capsys.readouterr().out
    assert "ck_widget_missing" in out
    assert "找不到" in out


def test_doc_without_machine_source_is_skipped(tmp_path: Path, capsys) -> None:
    doc = build_doc(
        "| ✅ | `anything` | 随便写 |\n",
        source="- DB column: `plugin.widget.kind` (Text)",
    )
    assert main(write_tree(tmp_path, doc)) == 0
    out = capsys.readouterr().out
    assert "skipped (no machine source)" in out


def test_constant_declaration_is_checked(tmp_path: Path) -> None:
    source = "- 固化常量: `ON_STATES`, `OFF_STATES`(constants.py)"
    doc = build_doc(
        "| ✅ | `on` | 开 |\n"
        "| ✅ | `off` | 关 |\n"
        "| ✅ | `archived` | 归档 |\n",
        source=source,
    )
    assert main(write_tree(tmp_path, doc)) == 0

    drifted = build_doc("| ✅ | `on` | 开 |\n", source=source)
    other = tmp_path / "drifted"
    other.mkdir()
    assert main(write_tree(other, drifted)) == 1


def test_yellow_and_red_rows_are_not_compared(tmp_path: Path) -> None:
    # 代码只约束 flag IN ('alpha');🟡/🔴 行写什么都不参与比较。
    source = "- DB constraint: `ck_widget_flag: flag IN ('alpha')`"
    doc = build_doc(
        "| ✅ | `alpha` | 已固化 |\n"
        "| 🟡 | `beta` | 实测未固化 |\n"
        "| 🔴 | `gamma` | 未观测 |\n",
        source=source,
    )
    assert main(write_tree(tmp_path, doc)) == 0


def test_numeric_and_quoted_values_are_not_conflated(tmp_path: Path) -> None:
    source = "- DB constraint: `ck_widget_rank: rank IN (1, 2)`"
    numeric = build_doc("| ✅ | `1` | 一 |\n| ✅ | `2` | 二 |\n", source=source)
    assert main(write_tree(tmp_path, numeric)) == 0

    quoted = build_doc("| ✅ | `'1'` | 一 |\n| ✅ | `'2'` | 二 |\n", source=source)
    other = tmp_path / "quoted"
    other.mkdir()
    assert main(write_tree(other, quoted)) == 1


def test_parse_in_values_reads_quotes_and_numbers() -> None:
    assert parse_in_values("kind IN ('daily', 'today')") == ["daily", "today"]
    assert parse_in_values("rank IN (1, 2)") == ["1", "2"]
    assert parse_in_values("size > 0") == []


def test_declarations_are_read_from_the_source_section() -> None:
    text = (
        "## 来源\n"
        "- DB constraint: `ck_widget_kind: kind IN ('daily')`\n"
        "- 固化常量: `ON_STATES`, `OFF_STATES`(constants.py)\n"
    )
    declarations = load_declarations(text)
    assert [(item.kind, item.name) for item in declarations] == [
        ("db", "ck_widget_kind"),
        ("constant", "ON_STATES"),
        ("constant", "OFF_STATES"),
    ]


def test_only_the_value_section_grade_column_is_read() -> None:
    text = (
        "## 取值\n"
        "\n"
        "| 等级 | 值 | 含义 |\n"
        "| :---: | --- | --- |\n"
        "| ✅ | `daily` | 天级 |\n"
        "\n"
        "## 实测分布\n"
        "\n"
        "| 状态 | 终态 |\n"
        "| --- | --- |\n"
        "| `daily` | ✅ |\n"
    )
    assert [value for _, value in doc_confirmed_values(text)] == ["daily"]


def test_constraints_and_constants_are_parsed_from_code(tmp_path: Path) -> None:
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    (models_dir / "widget.py").write_text(MODELS_SOURCE, encoding="utf-8")
    constraints = load_constraints(models_dir)
    assert constraints["ck_widget_kind"].values == frozenset({"daily", "today"})
    assert constraints["ck_widget_rank"].values == frozenset({"1", "2"})
    assert "ck_widget_size" not in constraints  # 范围约束没有 IN 值集,不参与比较

    constants_file = tmp_path / "constants.py"
    constants_file.write_text(CONSTANTS_SOURCE, encoding="utf-8")
    constants = load_constants(constants_file)
    assert constants["ON_STATES"] == frozenset({"on"})
    assert constants["OFF_STATES"] == frozenset({"off", "archived"})


def test_anchor_covering_definition_line_passes(tmp_path: Path) -> None:
    source = (
        CONSTRAINT_SOURCE + "\n"
        "- 文档锚点: `models/widget.py:4`\n"
        "- 文档锚点: `models/widget.py:2-8`\n"
    )
    doc = build_doc(
        "| ✅ | `daily` | 天级 |\n| ✅ | `today` | 实时 |\n",
        source=source,
    )
    assert main(write_tree(tmp_path, doc)) == 0


def test_stale_anchor_fails_with_actual_line_and_suggestion(
    tmp_path: Path, capsys
) -> None:
    source = CONSTRAINT_SOURCE + "\n- 文档锚点: `models/widget.py:1-2`\n"
    doc = build_doc(
        "| ✅ | `daily` | 天级 |\n| ✅ | `today` | 实时 |\n",
        source=source,
    )
    assert main(write_tree(tmp_path, doc)) == 1
    out = capsys.readouterr().out
    assert "models/widget.py:1-2" in out
    assert "定义行 4" in out
    assert "建议区间" in out
    assert "widget.py:4" in out


def test_constant_anchor_must_cover_assignment_line(tmp_path: Path, capsys) -> None:
    source = (
        "- 固化常量: `ON_STATES`, `OFF_STATES`(constants.py)\n"
        "- 文档锚点: `constants.py:1-2`\n"
    )
    doc = build_doc(
        "| ✅ | `on` | 开 |\n"
        "| ✅ | `off` | 关 |\n"
        "| ✅ | `archived` | 归档 |\n",
        source=source,
    )
    assert main(write_tree(tmp_path, doc)) == 1
    out = capsys.readouterr().out
    assert "ON_STATES" in out and "定义行 3" in out
    assert "OFF_STATES" in out and "定义行 4" in out


def test_missing_anchor_is_reported_but_not_a_failure(tmp_path: Path, capsys) -> None:
    doc = build_doc(
        "| ✅ | `daily` | 天级 |\n| ✅ | `today` | 实时 |\n",
        source=CONSTRAINT_SOURCE,
    )
    assert main(write_tree(tmp_path, doc)) == 0
    out = capsys.readouterr().out
    assert "anchor skipped (no path:line anchor)" in out


def test_comma_anchor_form_is_ignored(tmp_path: Path, capsys) -> None:
    source = CONSTRAINT_SOURCE + "\n- 文档锚点: `models/widget.py:1,4`\n"
    doc = build_doc(
        "| ✅ | `daily` | 天级 |\n| ✅ | `today` | 实时 |\n",
        source=source,
    )
    assert main(write_tree(tmp_path, doc)) == 0
    out = capsys.readouterr().out
    assert "anchor skipped (no path:line anchor)" in out


def test_load_anchors_reads_only_line_and_range_forms() -> None:
    text = (
        "- 代码: `tts_erp_v2/a.py:10`\n"
        "- 文档锚点: `tts_erp_v2/b.py:3-7`\n"
        "- 其他: `tts_erp_v2/c.py:100,151`、`docs/x.md:5`、`tts_erp_v2/d.py`\n"
    )
    anchors = load_anchors(text)
    assert [(anchor.path, anchor.start, anchor.end) for anchor in anchors] == [
        ("tts_erp_v2/a.py", 10, 10),
        ("tts_erp_v2/b.py", 3, 7),
    ]


def test_constant_defs_carry_assignment_lines(tmp_path: Path) -> None:
    constants_file = tmp_path / "constants.py"
    constants_file.write_text(CONSTANTS_SOURCE, encoding="utf-8")
    definitions = load_constant_defs(constants_file)
    assert definitions["ON_STATES"].line == 3
    assert definitions["OFF_STATES"].line == 4


def test_check_anchors_accepts_definition_span() -> None:
    from pathlib import Path as _Path

    anchors = load_anchors("- 代码: `tts_erp_v2/a.py:10-12`")
    issues, missing = check_anchors(
        "doc.md",
        anchors,
        [("CheckConstraint ck_x", _Path("tts_erp_v2/a.py"), 11, 12)],
    )
    assert issues == []
    assert missing == []


def test_coverage_counts_are_printed(tmp_path: Path, capsys) -> None:
    doc = build_doc(
        "| ✅ | `daily` | 天级 |\n| ✅ | `today` | 实时 |\n",
        source=CONSTRAINT_SOURCE,
    )
    assert main(write_tree(tmp_path, doc)) == 0
    out = capsys.readouterr().out
    assert "覆盖统计" in out
    assert "含「等级」列 1" in out


def test_repository_enum_docs_pass() -> None:
    """仓库里声明了机器来源的枚举文档必须与代码一致。"""
    assert main([]) == 0
