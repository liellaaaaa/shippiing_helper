"""Tests for order_parser.py."""

import pytest
from app.core.order_parser import (
    normalize_column_name,
    parse_pasted_data,
)


def test_parse_single_order_single_item():
    text = """订单号\t客户编号\t内部编号\t产品中文名\t规格kg\t订单量kg\t单价/kg
HT260304E01\tTOA-DOVECHEM\tSILI-001\t有机硅柔软剂\t25\t2400\t29.5"""
    orders, skipped, warning = parse_pasted_data(text)
    assert len(orders) == 1
    assert orders[0].order_no == "HT260304E01"
    assert len(orders[0].items) == 1
    assert orders[0].items[0].internal_code == "SILI-001"


def test_parse_single_order_multiple_items():
    text = """订单号\t客户编号\t内部编号\t产品中文名\t规格kg\t订单量kg
HT260304E01\tTOA-DOVECHEM\tSILI-001\t有机硅柔软剂A\t25\t2400
HT260304E01\tTOA-DOVECHEM\tSILI-002\t有机硅柔软剂B\t50\t1600"""
    orders, skipped, warning = parse_pasted_data(text)
    assert len(orders) == 1
    assert len(orders[0].items) == 2


def test_parse_same_product_multiple_lines_kept():
    """同产品多行（拆分录入，如 3000 拆 1000+2000）应全部保留，不再折叠"""
    text = """订单号\t客户编号\t内部编号\t产品中文名\t订单量kg
HT260304E01\tTOA-DOVECHEM\tSILI-001\t有机硅柔软剂\t1000
HT260304E01\tTOA-DOVECHEM\tSILI-001\t有机硅柔软剂\t2000"""
    orders, skipped, warning = parse_pasted_data(text)
    assert warning is None
    assert len(orders[0].items) == 2
    assert [i.quantity_kg for i in orders[0].items] == [1000, 2000]


def test_parse_missing_internal_code_skipped():
    text = """订单号\t客户编号\t内部编号\t产品中文名
HT260304E01\tTOA-DOVECHEM\tSILI-001\t有机硅柔软剂
HT260304E01\tTOA-DOVECHEM\t\t改性硅油"""
    orders, skipped, warning = parse_pasted_data(text)
    assert len(skipped) == 1


def test_normalize_column_name():
    assert normalize_column_name("订单号") == "order_no"
    assert normalize_column_name("Order No") == "order_no"
    assert normalize_column_name("H.S.Code") == "hs_code"

def test_layout14_no_header_multi_line_ingredients():
    """企业微信 14 列无表头版式：多行成分单元格 + 多个产品行。

    回归：HTHH20261224 订单 9 个产品只解析出 1 个。
    根因1：成分列换行产生的续行合并逻辑误把后续完整数据行当续行吞掉
           （客户编码 K7791 不匹配旧 WA/HT 排除规则）。
    根因2：无表头时回退到 23 列标准位置映射，与 14 列版式错位
           （内部编号取到外观列）。
    """
    text = (
        "K7791        HTHH20261224        朱颖怡        宏昊        海运        2000        1.34        2680        CF068M        黄色粉末        3403910000        皂洗剂        分散剂NNO 9084-06-04 80%\n"
        "元明粉 7757-82-6  20%        2026年12月24日\n"
        "K7791        HTHH20261224        朱颖怡        宏昊        海运        4000        1.68        6720        LB-182        黄色液体        3403910000        纺织柔软剂        聚二甲基硅氧烷（硅油）45% 9016-00-6，水：7732-18-5 46%\n"
        "K7791        HTHH20261224        朱颖怡        宏昊        海运        4000        1.27        5080        K187        无色液体        2942000000        螯合分散剂        三聚磷酸钠7758-29-4 40%\n"
        "葡萄糖酸钠527-07-1  10%\n"
        "水：7732-18-5 50%\n"
        "K7791        HTHH20261224        朱颖怡        宏昊        海运        960        2.51        2409.6        CF1281        黄色液体        3403910000        纺织柔软剂        亲水软油68153-35-5：95％+水：7732-18-5：5％"
    )
    orders, skipped, warning = parse_pasted_data(text)
    assert warning is None
    assert len(orders) == 1
    assert orders[0].order_no == "HTHH20261224"
    assert orders[0].customer_code == "K7791"
    assert len(orders[0].items) == 4
    assert len(skipped) == 0

    items = {i.internal_code: i for i in orders[0].items}
    assert set(items) == {"CF068M", "LB-182", "K187", "CF1281"}

    cf068m = items["CF068M"]
    assert cf068m.quantity_kg == 2000.0
    assert cf068m.unit_price == 1.34
    assert cf068m.total_amount == 2680.0
    assert cf068m.customs_name == "皂洗剂"
    assert cf068m.hs_code == "3403910000"
    assert cf068m.order_date == "2026年12月24日"
    assert "元明粉" in cf068m.customs_ingredients

    k187 = items["K187"]
    assert k187.quantity_kg == 4000.0
    assert "葡萄糖酸钠" in k187.customs_ingredients
    assert "水：7732-18-5 50%" in k187.customs_ingredients

    cf1281 = items["CF1281"]
    assert cf1281.quantity_kg == 960.0
    assert cf1281.total_amount == 2409.6


def test_layout14_not_confused_with_23col_standard():
    """23 列标准版式（无表头）不受 14 列版式检测影响：col8 是报关名称（中文），不是代码。"""
    text = (
        "张三\tHT260304E01\tWA254抬头\tPI\t2026-03-04\t李四\tWA254\t有机硅柔软剂\t硅油\tSILI-001\t25\t2400\t否\t无\t要求A\t2026年4月1日"
    )
    orders, skipped, warning = parse_pasted_data(text)
    assert len(orders) == 1
    assert orders[0].items[0].internal_code == "SILI-001"
