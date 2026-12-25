"""Order paste parser - parses tab/newline delimited order data into ParsedOrderSchema."""

from app.schemas.order import ParsedOrderSchema, OrderItemSchema, SkippedRowSchema


# Column name aliases mapping internal field names to possible column header names
COLUMN_MAPPING: dict[str, list[str]] = {
    "order_no": ["订单号", "Order No", "PO", "PO Number", "PI No", "HT"],
    "order_date_placed": ["下单日期", "Order Date"],
    "customer_code": ["客户编号", "客户编码", "Customer Code", "Client Code"],
    "internal_code": ["内部编号", "Internal Code", "Product Code", "SKU"],
    "product_cn": ["产品中文名", "Product Name (CN)", "Description"],
    "spec_kg": ["规格kg", "Spec", "Specification"],
    "quantity_kg": ["订单量kg", "Quantity", "QTY (kg)", "Order Qty"],
    "unit_price": ["单价/kg", "Unit Price", "Price per kg"],
    "total_amount": ["总金额", "Total Amount", "Amount"],
    "salesperson": ["业务员", "Salesperson", "Sales Rep"],
    "merchandiser": ["跟单员", "Merchandiser", "Merch"],
    "customs_name": ["报关名称", "Customs Name"],
    "hs_code": ["H.S.Code", "HS Code", "H.S.", "海关编码"],
    "order_requirement": ["订单要求", "Order Requirement", "要求"],
    "order_date": ["交货日期", "Delivery Date", "交期", "下单日期", "Order Date"],
    "production_deadline": ["生产交期", "Production Deadline"],
    "shipment_method": ["出货方式", "Shipment Method", "出运方式"],
    "shipment_channel": ["出货渠道", "Shipment Channel"],
    "customer_name": ["客户名称", "Customer Name"],
    "is_ordered": ["是否下单", "Is Ordered"],
    "shipment_title": ["出货抬头", "Shipment Title"],
    "document_type": ["单据类型", "Document Type"],
    "product_color": ["产品颜色", "Color"],
    "notes": ["备注", "Notes"],
}


def normalize_column_name(col_name: str) -> str | None:
    """Strip spaces and match against aliases. Return field name or None."""
    stripped = col_name.strip()
    if not stripped:
        return None
    for field_name, aliases in COLUMN_MAPPING.items():
        if stripped in aliases:
            return field_name
    return None


# Standard Excel column order (23 fields) — used as positional fallback when no header
STANDARD_COLUMN_ORDER: list[str | None] = [
    'salesperson',           # 0  业务员
    'order_no',             # 1  订单号/PI号
    'shipment_title',       # 2  出货抬头
    'document_type',        # 3  单据类型
    'order_date_placed',   # 4  下单日期
    'merchandiser',         # 5  跟单员
    'customer_code',        # 6  客户编号
    'product_cn',           # 7  产品中文名
    'customs_name',         # 8  报关名称
    'internal_code',        # 9  内部编号
    'spec_kg',             # 10 规格kg
    'quantity_kg',         # 11 订单量kg
    'price_adjusted',       # 12 是否调价
    'has_sample',           # 13 有无样品
    'order_requirement',    # 14 订单要求
    'order_date',           # 15 交货日期
    None,                  # 16 审核（不解析）
    None,                  # 17 销售区域（不解析）
    None,                  # 18 订单号（重复列）
    None,                  # 19 出货抬头（重复列）
    None,                  # 20 单据类型（重复列）
    None,                  # 21 跟单员（重复列）
    None,                  # 22 下单日期（重复列）
]


def detect_delimiter(raw_text: str) -> str:
    """检测分隔符：优先 Tab，其次连续空格（8空格），最后换行。"""
    if "\t" in raw_text:
        return "\t"
    # 企业微信在线表格复制可能产生连续空格（通常8个）
    import re
    if re.search(r"  {4,}", raw_text):
        return "SPACE"
    return "\n"


# 空格分隔符的拆分函数
def split_by_spaces(line: str) -> list[str]:
    """按连续空格拆分一行（兼容企业微信粘贴格式，保留空列）。

    企业微信在线表格复制时，列间用8个空格分隔。
    当某列为空时，会产生16个空格（前一列尾部8空格 + 后一列头部8空格），
    此时需插入一个空字符串以保留空列，避免后续列全部左移。
    """
    import re
    # 先按4+空格拆分，保留分隔符
    parts = re.split(r"( {4,})", line)
    result: list[str] = []
    for i, part in enumerate(parts):
        if i % 2 == 0:  # 值部分
            if part:
                result.append(part.strip())
        else:  # 分隔符部分（4+空格）
            # 若分隔符>=8空格，按每8空格一组计算，多出的组数表示空列
            if len(part) >= 8:
                empty_cols = len(part) // 8 - 1
                for _ in range(empty_cols):
                    result.append("")
    return result


def split_lines(text: str) -> list[str]:
    """Split by newline to get rows, filter empty lines, strip each part."""
    lines = text.split("\n")
    return [line.strip() for line in lines if line.strip()]


def merge_quoted_lines(lines: list[str], raw_text: str = "") -> list[str]:
    """
    合并被 Excel 引号包围或无引号的单元格换行打断的行。

    问题：Excel 单元格含换行时，复制粘贴会把一行拆成多行。

    逻辑：
    1. 引号模式：若上一行"订单要求"列以 " 开头但未以 " 结尾 → 后续行并入
    2. 列数模式：若上一行有 >=10 列（完整数据行），当前行只有 1 列（无分隔符） → 并入上一行的订单要求
    3. 空首列补齐：若原始文本中某行以空白开头，且列数少于上一行 → 补齐空首列
    """
    if not lines:
        return lines

    # 检测哪些行在原始文本中以空白开头（表示空首列），并记录原始行
    empty_leading_cols: dict[int, int] = {}  # line_idx -> 空首列数
    if raw_text:
        raw_lines = raw_text.split("\n")
        raw_idx = 0
        for line_idx in range(len(lines)):
            while raw_idx < len(raw_lines):
                raw = raw_lines[raw_idx]
                raw_idx += 1
                if raw.strip():
                    if raw != raw.lstrip():
                        # 计算空首列数：找到第一个非空白字符前的 tab 数
                        first_content = len(raw) - len(raw.lstrip())
                        tab_count = 0
                        for ch in raw[:first_content]:
                            if ch == "\t":
                                tab_count += 1
                        # 每个 tab 是一个列分隔符，+1 表示第一个空列
                        empty_leading_cols[line_idx] = tab_count + 1
                    break

    # 检测分隔符类型
    import re
    has_tab = any("\t" in line for line in lines[:5])
    use_space = not has_tab and any(re.search(r"  {4,}", line) for line in lines[:5])

    def split_cols(line: str) -> list[str]:
        if use_space:
            return split_by_spaces(line)
        return line.split("\t")

    def join_cols(parts: list[str]) -> str:
        if use_space:
            return "        ".join(parts)  # 8空格
        return "\t".join(parts)

    result: list[str] = []
    in_open_quote = False
    REQ_COL = 14
    FULL_ROW_MIN_COLS = 10

    i = 0
    while i < len(lines):
        line = lines[i]
        line_cols = split_cols(line)

        if result and in_open_quote:
            # 引号模式：合并续行
            if len(line_cols) == 1 and not line.endswith('"'):
                prev_parts = split_cols(result[-1])
                if len(prev_parts) > REQ_COL:
                    prev_parts[REQ_COL] = prev_parts[REQ_COL] + "\n" + line.strip()
                else:
                    prev_parts[-1] = prev_parts[-1] + "\n" + line.strip()
                result[-1] = join_cols(prev_parts)
                i += 1
                continue
            elif line.endswith('"') and not line.startswith('"'):
                prev_parts = split_cols(result[-1])
                if len(prev_parts) > REQ_COL:
                    prev_parts[REQ_COL] = prev_parts[REQ_COL] + "\n" + line.strip()
                else:
                    prev_parts[-1] = prev_parts[-1] + "\n" + line.strip()
                result[-1] = join_cols(prev_parts)
                in_open_quote = False
                i += 1
                continue
            elif len(line_cols) > 1 and line_cols[0].endswith('"') and not line_cols[0].startswith('"'):
                prev_parts = split_cols(result[-1])
                if len(prev_parts) > REQ_COL:
                    prev_parts[REQ_COL] = prev_parts[REQ_COL] + "\n" + line_cols[0]
                else:
                    prev_parts[-1] = prev_parts[-1] + "\n" + line_cols[0]
                result[-1] = join_cols(prev_parts)
                rest = join_cols(line_cols[1:])
                if rest.strip():
                    result.append(rest)
                in_open_quote = False
                i += 1
                continue

        # 列数模式：上一行是行首片段（列数不足，如 "WA495\tHT20260722RE" 仅客户编码+PI号），
        # 当前行是完整续行 → 拼接为完整数据行
        # 限制：片段须为 2~3 列（避免把 1 列标题行并入数据行），且不含可识别列名（表头）
        if result:
            prev_parts = split_cols(result[-1])
            if (
                2 <= len(prev_parts) <= 3
                and len(prev_parts) < FULL_ROW_MIN_COLS
                and len(line_cols) >= FULL_ROW_MIN_COLS
                and not any(normalize_column_name(p) for p in prev_parts)
            ):
                result[-1] = join_cols(prev_parts + line_cols)
                i += 1
                continue

        # 列数模式：上一行是完整数据行，当前行列数不足 → 续行
        if result:
            prev_parts = split_cols(result[-1])
            if len(prev_parts) >= FULL_ROW_MIN_COLS:
                # 情况1：当前行只有 1 列（无分隔符） → 整行并入上一行最后字段
                if len(line_cols) == 1:
                    continuation = line.strip()
                    if continuation:
                        if len(prev_parts) > REQ_COL:
                            prev_parts[REQ_COL] = prev_parts[REQ_COL] + "\n" + continuation
                        else:
                            prev_parts[-1] = prev_parts[-1] + "\n" + continuation
                        result[-1] = join_cols(prev_parts)
                        i += 1
                        continue
                # 情况2：当前行列数不足但 >1（单元格换行后残留尾部列）
                # 例：成分列换行导致 "水：7732-18-5，55%\t2026年5月25日\tTT 0..."
                # 第0列是续行文本，剩余列是上一行被"挤出来"的尾部字段
                elif len(line_cols) > 1 and len(line_cols) < len(prev_parts):
                    first_col = line_cols[0].strip()
                    # 空首列补齐：行以空白开头且首列为空 → 缺少前导空列，按空白数补齐
                    if line[0:1] in (" ", "\t"):
                        leading = len(line) - len(line.lstrip())
                        empty_leading_cols = 0
                        for ch in line[:leading]:
                            if ch == "\t":
                                empty_leading_cols += 1
                            elif ch == " ":
                                pass  # 连续空格算一个空列前缀
                        if empty_leading_cols > 0:
                            line_cols = [""] * empty_leading_cols + line_cols
                            result.append(line.strip())
                            i += 1
                            continue
                    # 判断第0列是否像续行文本（不含日期、数字编号、"是/否"等独立字段特征）
                    looks_like_continuation = (
                        first_col
                        and not re.match(r'^\d{4}[-/年]', first_col)           # 不是日期
                        and not re.match(r'^(是|否|yes|no)$', first_col, re.I)  # 不是是否字段
                        and not re.match(r'^WA\d', first_col)                    # 不是客户编码
                        and not re.match(r'^HT\d', first_col)                    # 不是PI号
                        and len(first_col) > 3                                    # 排除短数字
                        # 不是代码型编号（K7791 / B-40EA / CF1281 等，无空格的字母数字-连字符代码）
                        and not re.match(r'^[A-Za-z][A-Za-z0-9-]{1,15}$', first_col)
                        # 与上一行首列相同（同一客户编码开头）→ 是新数据行而非续行
                        and first_col != prev_parts[0]
                    )
                    if looks_like_continuation:
                        # 第0列 → 并入上一行最后字段
                        if len(prev_parts) > REQ_COL:
                            prev_parts[REQ_COL] = prev_parts[REQ_COL] + "\n" + first_col
                        else:
                            prev_parts[-1] = prev_parts[-1] + "\n" + first_col
                        # 剩余列 → 追加到上一行末尾
                        remaining = line_cols[1:]
                        prev_parts.extend(remaining)
                        result[-1] = join_cols(prev_parts)
                        i += 1
                        continue

        # 情况3：两个不完整片段行合并为完整行
        # 例：7列片段 + 8列片段 = 15列完整行（企业微信单元格内换行导致行被截断）
        if result:
            prev_parts = split_cols(result[-1])
            if (
                len(prev_parts) < FULL_ROW_MIN_COLS
                and len(line_cols) < FULL_ROW_MIN_COLS
                and len(prev_parts) + len(line_cols) >= FULL_ROW_MIN_COLS
                and not any(normalize_column_name(p) for p in prev_parts)
                and not any(normalize_column_name(p) for p in line_cols)
                # 守卫1：两行等宽 → 更可能是同一窄表的完整数据行，而非碎片
                # （如 6列表头+6列数据行的窄表，相邻两行各自完整）
                and len(prev_parts) != len(line_cols)
                # 守卫2：非空且相同的首列（如同一订单号/客户编码开头）→ 各自为完整行
                and (prev_parts[0].strip() != line_cols[0].strip() or not line_cols[0].strip())
            ):
                result[-1] = join_cols(prev_parts + line_cols)
                i += 1
                continue

        # 引号模式检查：若上一行的订单要求列以 " 开头但未以 " 结尾
        if result:
            prev_parts = split_cols(result[-1])
            req_field = prev_parts[REQ_COL] if len(prev_parts) > REQ_COL else prev_parts[-1]
            if req_field.startswith('"') and not req_field.endswith('"'):
                in_open_quote = True
                # 当前行也要并入（不 append）
                if len(prev_parts) > REQ_COL:
                    prev_parts[REQ_COL] = prev_parts[REQ_COL] + "\n" + line.strip()
                else:
                    prev_parts[-1] = prev_parts[-1] + "\n" + line.strip()
                result[-1] = join_cols(prev_parts)
                i += 1
                continue

        result.append(line)
        i += 1

    return result


def parse_header(header_line: str, delimiter: str) -> dict[int, str]:
    """Parse first row as header, return {col_index: field_name} dict."""
    # delimiter=="SPACE" 时不能按字面 "SPACE" split，须走 split_by_spaces
    if delimiter == "SPACE":
        parts = split_by_spaces(header_line)
    else:
        parts = [p.strip() for p in header_line.split(delimiter)]
    col_map: dict[int, str] = {}
    for i, part in enumerate(parts):
        field_name = normalize_column_name(part)
        if field_name is not None:
            col_map[i] = field_name
    return col_map


def build_positional_map(col_count: int) -> dict[int, str]:
    """Build column map from standard Excel column order (positional fallback).

    Uses len(STANDARD_COLUMN_ORDER) as upper bound instead of col_count,
    so that merged continuation rows (with extra columns) are fully mapped.
    """
    col_map: dict[int, str] = {}
    for i, field_name in enumerate(STANDARD_COLUMN_ORDER):
        if field_name is not None:
            col_map[i] = field_name
    return col_map


# 企业微信销售订单 14 列版式（无表头，纯数据行粘贴）：
# 客户编码|订单号|业务员|出货抬头|出货渠道|订单量kg|单价/kg|总金额|内部编号|外观|H.S.Code|报关名称|成分|交货日期
LAYOUT_14: dict[int, str] = {
    0: "customer_code",
    1: "order_no",
    2: "salesperson",
    3: "shipment_title",
    4: "shipment_channel",
    5: "quantity_kg",
    6: "unit_price",
    7: "total_amount",
    8: "internal_code",
    9: "product_appearance",
    10: "hs_code",
    11: "customs_name",
    12: "customs_ingredients",
    13: "order_date",
}


def _matches_layout_14(first_row_parts: list[str]) -> bool:
    """判断无表头数据行是否符合 14 列企业微信版式。

    双信号判据，降低与 23 列标准版式混淆的误判：
    - col1 像 PI/订单号（HT/PI/PO 开头的字母数字，或日期）
    - col8 像内部编号（无空格的字母数字-连字符代码，如 CF068M / LB-182 / K42-P）
    """
    import re

    if len(first_row_parts) < 14:
        return False
    order_no = first_row_parts[1].strip()
    internal_code = first_row_parts[8].strip()
    ok_order = bool(
        re.match(r"^(HT|PI|PO)[A-Z0-9]{4,}$", order_no, re.I)
        or re.match(r"^\d{4}[-/年]", order_no)
    )
    ok_code = bool(re.match(r"^[A-Za-z][A-Za-z0-9-]{1,15}$", internal_code))
    return ok_order and ok_code


def parse_row(parts: list[str], col_map: dict[int, str]) -> dict[str, str | float | None]:
    """Map row parts to field names using col_map."""
    row_data: dict[str, str | float | None] = {}
    for col_idx, field_name in col_map.items():
        if col_idx < len(parts):
            value = parts[col_idx].strip()
            if field_name in ("spec_kg", "quantity_kg", "unit_price", "total_amount"):
                parsed = _parse_float(value)
                row_data[field_name] = parsed
            else:
                row_data[field_name] = value if value else None
        else:
            row_data[field_name] = None
    return row_data


def _parse_float(value: str) -> float | None:
    """Safe float parsing, return None on failure."""
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def parse_pasted_data(
    raw_text: str,
) -> tuple[list[ParsedOrderSchema], list[SkippedRowSchema], str | None]:
    """
    Parse pasted order data.

    Returns:
        tuple of (list of ParsedOrderSchema, list of SkippedRowSchema, warning string or None)
    """
    if not raw_text.strip():
        return [], [], None

    # 先修复引号打断的行，再检测分隔符
    lines = split_lines(raw_text)
    lines = merge_quoted_lines(lines, raw_text)

    if not lines:
        return [], [], None

    delimiter = detect_delimiter(lines[0])

    # 统一拆分函数：Tab 用 split("\t")，空格用 split_by_spaces
    def split_line(line: str) -> list[str]:
        if delimiter == "SPACE":
            return split_by_spaces(line)
        return line.split(delimiter)

    # Parse header — fall back to positional mapping if header yields < 2 mapped fields
    col_map = parse_header(lines[0], delimiter)
    has_header = len(col_map) >= 2
    if not has_header:
        col_count = len(split_line(lines[0]))
        # Short format (8 cols): order_no | customer_code | internal_code | product | spec_kg | qty_kg | unit_price | total_amount
        # Long format (>=10 cols): full 23-column standard, first row is data
        if col_count == 8:
            # Map to short format directly: order_no=0, customer_code=1, internal_code=2, ...
            SHORT_FORMAT = ["order_no", "customer_code", "internal_code", "product_cn", "spec_kg", "quantity_kg", "unit_price", "total_amount"]
            col_map = {i: v for i, v in enumerate(SHORT_FORMAT)}
            has_header = False   # 8-col short format has no header row — first line is data
        else:
            # For long rows: treat first line as data row
            if _matches_layout_14(split_line(lines[0])):
                # 企业微信 14 列版式（客户编码开头、内部编号在第 9 列）
                col_map = dict(LAYOUT_14)
            else:
                col_map = build_positional_map(col_count)

    # Parse data rows — skip header row if present
    raw_items: list[dict] = []
    skipped_rows: list[SkippedRowSchema] = []
    data_start = 1 if has_header else 0

    for i, line in enumerate(lines[data_start:], start=data_start + 2):
        parts = [p.strip() for p in split_line(line)]
        row_data = parse_row(parts, col_map)

        order_no = row_data.get("order_no")
        internal_code = row_data.get("internal_code")

        if not order_no or not internal_code:
            skipped_rows.append(
                SkippedRowSchema(
                    line_index=i,
                    reason="order_no or internal_code is empty",
                    raw_data=parts,
                )
            )
        else:
            raw_items.append(row_data)

    # 同产品多行全部保留（不按 订单号+内部编码 折叠，支持 3000 拆 1000+2000 等拆分录入）
    orders_by_no: dict[str, ParsedOrderSchema] = {}

    for item in raw_items:
        order_no = str(item["order_no"])

        if order_no not in orders_by_no:
            orders_by_no[order_no] = ParsedOrderSchema(
                order_no=order_no,
                customer_code=item.get("customer_code"),
                salesperson=item.get("salesperson"),
                items=[],
            )

        # Build OrderItemSchema from item data
        order_item = OrderItemSchema(
            internal_code=str(item["internal_code"]),
            product_cn=item.get("product_cn"),
            spec_kg=item.get("spec_kg") if isinstance(item.get("spec_kg"), float) else None,
            quantity_kg=item.get("quantity_kg") if isinstance(item.get("quantity_kg"), float) else None,
            unit_price=item.get("unit_price") if isinstance(item.get("unit_price"), float) else None,
            total_amount=item.get("total_amount") if isinstance(item.get("total_amount"), float) else None,
            customs_name=item.get("customs_name"),
            hs_code=item.get("hs_code"),
            order_requirement=item.get("order_requirement"),
            order_date=item.get("order_date"),
            order_date_placed=item.get("order_date_placed"),
            production_deadline=item.get("production_deadline"),
            shipment_method=item.get("shipment_method"),
            shipment_channel=item.get("shipment_channel"),
            salesperson=item.get("salesperson"),
            merchandiser=item.get("merchandiser"),
            price_adjusted=item.get("price_adjusted"),
            has_sample=item.get("has_sample"),
            order_confirmed=item.get("order_confirmed"),
            spec_abnormal=item.get("spec_abnormal"),
            shipment_title=item.get("shipment_title"),
            document_type=item.get("document_type"),
            product_appearance=item.get("product_appearance"),
            customs_ingredients=item.get("customs_ingredients"),
        )
        orders_by_no[order_no].items.append(order_item)

    # Check for header conflicts within each order
    for order_no, order in orders_by_no.items():
        first_customer = order.items[0].product_cn  # using product_cn as placeholder for customer
        first_salesperson = None
        for item in order.items:
            # Check if any item has different customer code or salesperson info
            pass  # Already handled via item-level fields
        # header_conflict_warning logic would check across items, not needed here

    # Inject customs name matching logic before returning
    from app.services.customs_name_service import CustomsNameService

    customs_svc = CustomsNameService.get_instance()

    for order in orders_by_no.values():
        for item in order.items:
            json_data = customs_svc.lookup(item.internal_code)
            if json_data is None:
                item.customs_match_status = "not_found"
                continue

            # Collect conflict types
            conflict_types = []
            if item.customs_name and item.customs_name != json_data.get("customs_name"):
                conflict_types.append("customs_name")
            if item.hs_code and item.hs_code != json_data.get("product_code"):
                conflict_types.append("hs_code")

            if conflict_types:
                item.customs_match_status = "conflict"
                if "customs_name" in conflict_types:
                    item.conflict_customs_name = json_data.get("customs_name")
                if "hs_code" in conflict_types:
                    item.conflict_hs_code = json_data.get("product_code")
                # Fill other fields even in conflict
                item.customs_ingredients = json_data.get("components")
                item.product_code = json_data.get("product_code")
                item.product_appearance = json_data.get("product_appearance")
            elif not item.customs_name:
                # Empty - auto-fill
                item.customs_name = json_data.get("customs_name")
                item.customs_ingredients = json_data.get("components")
                item.product_code = json_data.get("product_code")
                item.product_appearance = json_data.get("product_appearance")
                item.hs_code = item.hs_code or json_data.get("product_code")
                item.customs_match_status = "filled"
            else:
                # Perfect match
                item.customs_match_status = "matched"
                item.hs_code = item.hs_code or json_data.get("product_code")
                item.customs_ingredients = json_data.get("components")
                item.product_code = json_data.get("product_code")
                item.product_appearance = json_data.get("product_appearance")

    return list(orders_by_no.values()), skipped_rows, None


# ── PI合同表解析（17列，企业微信在线表格格式）───────────────────────────────────
# 实测样本列位置（17列，0-indexed）：
#  Col  0: 客户编码 (WA231)
#  Col  1: PI号 (HT260630SZ)
#  Col  2: 业务员 (邓素珍)
#  Col  3: 出货抬头 (宏昊)
#  Col  4: 运输方式 (海运)
#  Col  5: 数量 (2500)
#  Col  6: 单价 (1.73)
#  Col  7: 金额 (4325)
#  Col  8: 内部编码 (B-40EA)
#  Col  9: 产品颜色 (棕黑色粘稠液体)
#  Col 10: 海关编码/HS Code (3402900000)
#  Col 11: 报关品名 (固色剂)
#  Col 12: 报关成分 (双酚S：80-09-1；52%...)
#  Col 13: 日期 (2026年6月30日)
#  Col 14: 付款方式 (LC0)
#  Col 15: 订单确认时间 (2026-07-02 21:52)
#  Col 16: 是否下单 (是/否)

PI_CONTRACT_COL_ORDER: list[str | None] = [
    "customer_code",          # 0 客户编码
    "pi_no",                  # 1 PI号
    "salesperson",             # 2 业务员
    "shipment_title",          # 3 出货抬头（实测有数据，设计文档标为空）
    "shipment_method",          # 4 运输方式（实测有数据，设计文档标为空）
    "quantity_kg",            # 5 数量
    "unit_price",             # 6 单价
    "total_amount",           # 7 金额
    "internal_code",          # 8 内部编码
    "product_color",          # 9 产品颜色
    "hs_code",                # 10 海关编码
    "customs_name",           # 11 报关品名
    "customs_ingredients",    # 12 报关成分
    "pi_date",                # 13 日期
    "payment_terms",          # 14 付款方式（实测有数据LC0）
    "order_confirm_datetime", # 15 订单确认时间（2026-07-02 21:52）
    "is_ordered",             # 16 是否下单
]


def parse_pi_contract_table(
    raw_text: str,
) -> tuple[list[ParsedOrderSchema], list[SkippedRowSchema], str | None]:
    """
    解析 PI 合同表粘贴数据（企业微信在线表格格式，17列）。

    与 parse_pasted_data 共用分隔符检测、引号修复逻辑，
    仅列映射和字段聚合规则不同。
    """
    if not raw_text.strip():
        return [], [], None

    lines = split_lines(raw_text)
    lines = merge_quoted_lines(lines, raw_text)
    if not lines:
        return [], [], None

    delimiter = detect_delimiter(lines[0])

    def split_line(line: str) -> list[str]:
        if delimiter == "SPACE":
            return split_by_spaces(line)
        return line.split(delimiter)

    # 尝试按 header 解析（需要 ≥2 个可识别列名）
    col_map = parse_header(lines[0], delimiter)
    has_header = len(col_map) >= 2

    # 如果没有可用 header，用位置映射
    if not has_header:
        col_count = len(split_line(lines[0]))
        col_map = _build_pi_contract_positional_map(col_count)

    data_start = 1 if has_header else 0
    raw_items: list[dict] = []
    skipped_rows: list[SkippedRowSchema] = []

    for i, line in enumerate(lines[data_start:], start=data_start + 2):
        parts = [p.strip() for p in split_line(line)]
        row_data = _parse_pi_contract_row(parts, col_map)

        pi_no = row_data.get("pi_no")
        internal_code = row_data.get("internal_code")

        if not pi_no or not internal_code:
            skipped_rows.append(
                SkippedRowSchema(
                    line_index=i,
                    reason="pi_no or internal_code is empty",
                    raw_data=parts,
                )
            )
        else:
            raw_items.append(row_data)

    # 同产品多行全部保留（不按 pi_no+内部编码 折叠）
    orders_by_no: dict[str, ParsedOrderSchema] = {}

    for item in raw_items:
        pi_no = str(item["pi_no"])
        if pi_no not in orders_by_no:
            orders_by_no[pi_no] = ParsedOrderSchema(
                order_no=pi_no,
                customer_code=item.get("customer_code"),
                salesperson=item.get("salesperson"),
                pi_date=item.get("pi_date"),
                shipment_method=item.get("shipment_method"),
                shipment_title=item.get("shipment_title"),
                items=[],
            )

        order_item = OrderItemSchema(
            internal_code=str(item["internal_code"]),
            product_cn=None,  # 销售订单表提供
            spec_kg=None,
            quantity_kg=item.get("quantity_kg"),
            unit_price=item.get("unit_price"),   # PI合同表 Col 6 有单价
            total_amount=item.get("total_amount"),
            customs_name=item.get("customs_name"),
            hs_code=item.get("hs_code"),
            customs_ingredients=item.get("customs_ingredients"),
            product_appearance=item.get("product_color"),  # Col 9
            shipment_method=item.get("shipment_method"),    # Col 4 运输方式
        )
        orders_by_no[pi_no].items.append(order_item)

    return list(orders_by_no.values()), skipped_rows, None


def _build_pi_contract_positional_map(col_count: int) -> dict[int, str]:
    """Build column map from PI contract table positional order."""
    col_map: dict[int, str] = {}
    for i, field_name in enumerate(PI_CONTRACT_COL_ORDER):
        if field_name is not None and i < col_count:
            col_map[i] = field_name
    return col_map


def _parse_pi_contract_row(
    parts: list[str], col_map: dict[int, str]
) -> dict[str, str | float | None]:
    """Parse a single PI contract table row."""
    row_data: dict[str, str | float | None] = {}
    for col_idx, field_name in col_map.items():
        if col_idx < len(parts):
            value = parts[col_idx].strip()
            if field_name in ("quantity_kg", "total_amount", "unit_price"):
                row_data[field_name] = _parse_float(value)
            else:
                row_data[field_name] = value if value else None
        else:
            row_data[field_name] = None
    return row_data