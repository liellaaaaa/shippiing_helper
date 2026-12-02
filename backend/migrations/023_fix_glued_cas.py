# -*- coding: utf-8 -*-
"""
修复被吞入含量数字的 CAS 号（组分校准）。

根因：成分文本解析时 CAS 正则第三段允许 1~3 位，遇到「水7732-18-570%」
这类 CAS 与含量粘连的文本，把含量数字吞进了 CAS（7732-18-5 + 70% 被解析成
7732-18-570），污染随「确认导入」回写扩散到台账与订单成分。

修复规则（只修可确证的，不做有风险的猜测）：
  1. 成分名有权威 CAS（成分库 ingredient_mappings / 内置映射）→ 以权威值为准
  2. CAS 第三段多出的数字 == 该行含量数字（自证粘连，如 7732-18-570 + 70%）
     → 剥离多余数字
  3. 文本中「CAS + 多余数字 + 空格 + 相同含量」→ 删多余数字
  4. 文本中「CAS + 多余数字 + %」→ 拆回 CAS + 含量
其余情况保留原值并在报告中列出，等待人工确认。

范围：
  - msds_product_ledger.composition（JSON）
  - order_pi_records.components（文本）
  - pi_contract_items.customs_composition（文本）
  - pi_data.customs_composition（文本）
顺带：composition 中纯数字含量补「%」（与导入逻辑一致）。

用法：
  python backend/migrations/023_fix_glued_cas.py            # 预览
  python backend/migrations/023_fix_glued_cas.py --apply    # 执行
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DB_PATH = os.environ.get(
    "SHIPPING_DB_PATH",
    os.path.join(ROOT, "data", "shipping_helper.db"),
)

# 成分名 -> 权威 CAS（成分库 ingredient_mappings 查证 + 外部核实）
NAME_CAS = {
    "水": "7732-18-5",
    "葡萄糖酸钠": "527-07-1",
    "分散剂NNO": "9084-06-4",
}

# 第三段 >= 2 位的「坏号」形状：7732-18-570
BAD_CAS = re.compile(r"^(\d{2,7}-\d{1,2}-\d)(\d{1,3})$")
# 文本：CAS + 多余数字 + 空格 + 相同含量（回写产物）
GLUE_TEXT = re.compile(r"(\d{2,7}-\d{1,2}-\d)(\d{1,3})\s+(?=(\d+(?:\.\d+)?)\s*[%％])")
# 文本：CAS 尾部多余数字 + 行尾相同数字（老数据含量缺 %，如 7732-18-560 60）
GLUE_TEXT_NOPCT = re.compile(r"(\d{2,7}-\d{1,2}-\d)(\d{1,3})\s+(\d+(?:\.\d+)?)(?=\s*(?:$|[,;，；\n]))", re.M)
# 文本：含量后粘连重复数字（如 60%60 → 60%，历史修复脚本的残值）
MANGLED_PCT = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)%\1(?![\d.])")
# 文本：CAS 直接粘连数字+%
GLUE_DIRECT = re.compile(r"(\d{2,7}-\d{1,2}-\d)(\d{1,3})\s*[%％]")
# 文本中可直接确证的源头坏号（9084-06-4 为分散剂NNO 权威 CAS，外部核实）
BAD_TOKEN_FIX = re.compile(r"(?<![\d-])9084-06-0\d(?!\d)")
BAD_TOKEN_NEW = "9084-06-4"


def fix_cas_value(cas: str, name: str, pct: str) -> tuple[str, str]:
    """返回 (新cas, 修复方式说明)；无需修复时方式为空串。"""
    cas = (cas or "").strip()
    m = BAD_CAS.match(cas)
    if not m:
        return cas, ""
    base, extra = m.group(1), m.group(2)
    n = (name or "").strip()
    if n in NAME_CAS:
        return NAME_CAS[n], f"按成分库权威值修复（{n}）"
    pct_digits = re.match(r"(\d+)", (pct or "").replace("%", ""))
    if pct_digits and extra == pct_digits.group(1):
        return base, f"剥离粘连的含量数字 {extra}"
    return cas, ""  # 无法确证，保留原值待人工确认


def fix_pct(pct: str) -> str:
    """纯数字含量补 %，与前端导入逻辑一致。"""
    pct = (pct or "").strip()
    if pct and re.fullmatch(r"\d+(?:\.\d+)?", pct):
        return f"{pct}%"
    return pct


def fix_composition_json(comps: list) -> tuple[list, bool, list]:
    changed = False
    notes = []
    for c in comps:
        cas = (c.get("cas") or "").strip()
        if not cas:
            continue
        new_cas, how = fix_cas_value(cas, c.get("component_cn") or "", c.get("percentage") or "")
        if how:
            notes.append(f"    {c.get('component_cn','')}: {cas} -> {new_cas} ({how})")
            c["cas"] = new_cas
            changed = True
        new_pct = fix_pct(c.get("percentage") or "")
        if new_pct != (c.get("percentage") or ""):
            notes.append(f"    {c.get('component_cn','')}: 含量 {c.get('percentage')} -> {new_pct} (补%)")
            c["percentage"] = new_pct
            changed = True
    return comps, changed, notes


def fix_text(text: str) -> tuple[str, bool]:
    if not text:
        return text, False
    out = GLUE_DIRECT.sub(r"\1 \2%", text)
    out = GLUE_TEXT.sub(lambda m: f"{m.group(1)} " if m.group(2) == m.group(3) else m.group(0), out)
    out = GLUE_TEXT_NOPCT.sub(
        lambda m: f"{m.group(1)} {m.group(3)}%" if m.group(2) == m.group(3) else m.group(0), out
    )
    out = MANGLED_PCT.sub(r"\1%", out)
    out = BAD_TOKEN_FIX.sub(BAD_TOKEN_NEW, out)
    return out, out != text


def backup_db():
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = f"{DB_PATH}.bak_before_cas_fix_{ts}"
    shutil.copy2(DB_PATH, bak)
    return bak


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="实际写库（默认仅预览）")
    args = ap.parse_args()

    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    plan = []  # (table, rowid, col, new_value, notes)

    # 1. msds_product_ledger.composition（JSON）
    for r in db.execute("SELECT id, composition FROM msds_product_ledger"):
        raw = r["composition"] or ""
        if not raw.strip():
            continue
        try:
            comps = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        new_comps, changed, notes = fix_composition_json(comps)
        if changed:
            plan.append(("msds_product_ledger", r["id"], "composition",
                         json.dumps(new_comps, ensure_ascii=False), "\n".join(notes)))

    # 2. 文本列
    for table, col in [
        ("order_pi_records", "components"),
        ("pi_contract_items", "customs_composition"),
        ("pi_data", "customs_composition"),
    ]:
        cols = [c[1] for c in db.execute(f"PRAGMA table_info({table})")]
        if col not in cols:
            print(f"[跳过] {table}.{col} 不存在")
            continue
        pk = "id" if "id" in cols else "rowid"
        for r in db.execute(f"SELECT {pk} AS rid, {col} AS t FROM {table}"):
            new_t, changed = fix_text(r["t"] or "")
            if changed:
                plan.append((table, r["rid"], col, new_t, "    文本粘连修复"))

    print(f"待修复 {len(plan)} 条：")
    for table, rid, col, new_val, notes in plan:
        print(f"  {table}#{rid} ({col})")
        print(notes)
        if col == "composition":
            # 打印修复后坏号检查
            residual = [c.get("cas") for c in json.loads(new_val) if BAD_CAS.match(c.get("cas") or "")]
            if residual:
                print(f"    [警告] 修复后仍有坏号形状: {residual}")

    if not args.apply:
        print("\n预览模式，未写库。加 --apply 执行。")
        return

    bak = backup_db()
    print(f"\n已备份: {bak}")
    for table, rid, col, new_val, _ in plan:
        db.execute(f"UPDATE {table} SET {col} = ? WHERE {pk_col(table)} = ?", (new_val, rid))
    db.commit()
    print(f"已更新 {len(plan)} 条记录。")


def pk_col(table: str) -> str:
    return "id"


if __name__ == "__main__":
    main()
