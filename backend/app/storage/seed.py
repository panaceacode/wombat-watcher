from __future__ import annotations

from app.harness.models import (
    EntityLink,
    MacroSubscription,
    PriceTrigger,
    TickerProfile,
)
from app.storage.base import Storage

# Clean initial 6 US tickers (no fake holdings, no fake prices, no fake demo events)
DEFAULT_TICKERS: list[dict] = [
    {
        "symbol": "NVDA",
        "name": "NVIDIA Corporation",
        "status": "watching",
        "sector": "AI 半导体",
        "default_strategy_id": "fundamental-core",
        "links": [
            ("TSM", "supplier", "台积电先进制程与 CoWoS 封装产能直接决定出货上限", 0.95),
            ("MSFT", "customer", "微软 Azure AI 资本开支为核心需求锚点", 0.90),
            ("GOOGL", "customer", "谷歌云 GPU/TPU 混合资本开支指引", 0.85),
            ("AMD", "peer", "AI 加速器竞争对手与客户议价参照", 0.72),
            ("AVGO", "peer", "定制 ASIC 对通用 GPU 份额的边际替代", 0.75),
            ("INTC", "peer", "x86/数据中心竞争及美国本土代工政策参照", 0.45),
        ],
    },
    {
        "symbol": "GOOGL",
        "name": "Alphabet Inc.",
        "status": "watching",
        "sector": "云与数字广告",
        "default_strategy_id": "fundamental-core",
        "links": [
            ("MSFT", "peer", "公有云与企业 AI 助手正面竞争", 0.90),
            ("NVDA", "supplier", "AI 基础设施资本开支与 GPU 采购成本", 0.85),
            ("META", "peer", "数字广告景气度与短视频变现对标", 0.82),
            ("AVGO", "supplier", "自研 TPU 定制芯片合作供应链", 0.78),
            ("AMZN", "peer", "云市场份额与零售广告竞争", 0.80),
        ],
    },
    {
        "symbol": "MSFT",
        "name": "Microsoft Corporation",
        "status": "watching",
        "sector": "企业云与 AI",
        "default_strategy_id": "fundamental-core",
        "links": [
            ("NVDA", "supplier", "Azure AI 集群 GPU 供给与 CapEx 传导", 0.90),
            ("GOOGL", "peer", "云计算与企业 AI 竞争对标", 0.88),
            ("AMZN", "peer", "AWS 增速与云厂商定价权对标", 0.85),
            ("ORCL", "peer", "企业数据库与 AI 算力外包需求参照", 0.65),
        ],
    },
    {
        "symbol": "INTC",
        "name": "Intel Corporation",
        "status": "watching",
        "sector": "半导体制造与 CPU",
        "default_strategy_id": "fundamental-core",
        "links": [
            ("TSM", "peer", "晶圆代工良率与先进制程追赶直接对手", 0.95),
            ("AMD", "peer", "PC 与服务器 x86 CPU 份额争夺", 0.92),
            ("ASML", "supplier", "High-NA EUV 光刻机交付节奏", 0.80),
            ("NVDA", "peer", "数据中心算力预算挤占效应", 0.70),
        ],
    },
    {
        "symbol": "SOFI",
        "name": "SoFi Technologies, Inc.",
        "status": "watching",
        "sector": "数字银行与金融科技",
        "default_strategy_id": "macro-catalyst",
        "links": [
            ("BULL", "peer", "同为面向新生代投资者的美股金融科技平台", 0.75),
            ("HOOD", "peer", "零售用户活跃度与金融产品交叉销售参照", 0.82),
            ("NU", "peer", "数字银行 ROE 与信用周期对标", 0.78),
            ("AFRM", "peer", "消费信贷资金成本与逾期率风向标", 0.70),
        ],
    },
    {
        "symbol": "BULL",
        "name": "Webull Corporation",
        "status": "watching",
        "sector": "互联网券商与金融科技",
        "default_strategy_id": "macro-catalyst",
        "links": [
            ("HOOD", "peer", "美股零售券商成交量、期权收入与净入金核心对标", 0.94),
            ("IBKR", "peer", "全球活跃交易者与保证金/闲置现金利息模式对标", 0.82),
            ("SOFI", "peer", "金融科技零售用户生态与宏观利率敏感度共振", 0.75),
            ("SCHW", "peer", "净利息收入与利率周期敏感度参照", 0.68),
        ],
    },
]

# 15 macro indicators across 3 categories (7 core enabled; values auto-synced from FRED & economic calendar)
DEFAULT_MACRO_SUBS: list[dict] = [
    # Category 1: Monetary Policy & Rates
    {
        "macro_id": "fomc_decision",
        "category": "monetary",
        "name": "FOMC 议息会议决议 + 点阵图 + 发布会",
        "frequency": "每年 8 次",
        "enabled": True,
        "importance": "critical",
        "unit": "%",
        "sensitivity_symbols": ["NVDA", "GOOGL", "MSFT", "INTC", "SOFI", "BULL"],
        "fred_series": "DFEDTARU",
        "notes": "直接决定无风险利率中枢：利好/压制科技股估值分母端，并对 SOFI 借贷需求与 BULL 闲置现金利息收入产生反向双刃剑效应。",
    },
    {
        "macro_id": "fomc_minutes",
        "category": "monetary",
        "name": "FOMC 会议纪要 (Minutes)",
        "frequency": "议息后 3 周",
        "enabled": False,
        "importance": "high",
        "unit": "",
        "sensitivity_symbols": ["SOFI", "BULL", "NVDA", "MSFT"],
        "notes": "观察票委内部对通胀黏性和缩表节奏的真实分歧。",
    },
    {
        "macro_id": "fed_speeches",
        "category": "monetary",
        "name": "美联储核心官员讲话",
        "frequency": "不定期",
        "enabled": False,
        "importance": "medium",
        "unit": "",
        "sensitivity_symbols": ["SOFI", "BULL", "GOOGL"],
        "notes": "重点盯主席鲍威尔与纽约联储主席对预期管理的措辞变化。",
    },
    {
        "macro_id": "us10y_yield",
        "category": "monetary",
        "name": "10 年期美债收益率与 2Y-10Y 利差",
        "frequency": "每日实时",
        "enabled": True,
        "importance": "critical",
        "unit": "%",
        "sensitivity_symbols": ["NVDA", "GOOGL", "MSFT", "INTC", "SOFI", "BULL"],
        "fred_series": "DGS10",
        "notes": "全球权益资产 DCF 折现锚点，突破 4.5% 通常压制成长股估值倍数。",
    },
    # Category 2: Inflation & Labor
    {
        "macro_id": "cpi",
        "category": "inflation_labor",
        "name": "CPI / 核心 CPI 同比",
        "frequency": "每月一次",
        "enabled": True,
        "importance": "critical",
        "unit": "%",
        "sensitivity_symbols": ["NVDA", "GOOGL", "MSFT", "SOFI", "BULL", "INTC"],
        "fred_series": "CPIAUCSL",
        "notes": "短线市场波动最大的通胀指标，核心关注住房与超级核心服务通胀。",
    },
    {
        "macro_id": "pce",
        "category": "inflation_labor",
        "name": "PCE / 核心 PCE 物价指数",
        "frequency": "每月一次",
        "enabled": True,
        "importance": "critical",
        "unit": "%",
        "sensitivity_symbols": ["NVDA", "GOOGL", "MSFT", "SOFI", "BULL"],
        "fred_series": "PCEPI",
        "notes": "美联储官方最核心的 2% 通胀目标锚点。",
    },
    {
        "macro_id": "ppi",
        "category": "inflation_labor",
        "name": "PPI 生产者物价指数",
        "frequency": "每月一次",
        "enabled": False,
        "importance": "medium",
        "unit": "%",
        "sensitivity_symbols": ["INTC", "NVDA"],
        "fred_series": "PPIACO",
        "notes": "CPI 与企业上游成本压力的领先信号。",
    },
    {
        "macro_id": "nfp",
        "category": "inflation_labor",
        "name": "非农就业 (NFP) + 失业率 + 时薪",
        "frequency": "每月首个周五",
        "enabled": True,
        "importance": "critical",
        "unit": "k",
        "sensitivity_symbols": ["SOFI", "BULL", "GOOGL", "MSFT", "NVDA", "INTC"],
        "fred_series": "PAYEMS",
        "notes": "验证软着陆 vs 衰退风险，直接影响 SOFI 信贷违约预期与降息速度。",
    },
    {
        "macro_id": "initial_jobless_claims",
        "category": "inflation_labor",
        "name": "每周初请失业金人数",
        "frequency": "每周四",
        "enabled": True,
        "importance": "high",
        "unit": "k",
        "sensitivity_symbols": ["SOFI", "GOOGL", "MSFT"],
        "fred_series": "ICSA",
        "notes": "高频监测就业市场是否突然转冷，突破 260k 需提高警惕。",
    },
    {
        "macro_id": "jolts_adp",
        "category": "inflation_labor",
        "name": "JOLTS 职位空缺数 / ADP 小非农",
        "frequency": "每月一次",
        "enabled": False,
        "importance": "medium",
        "unit": "k",
        "sensitivity_symbols": ["SOFI", "MSFT"],
        "fred_series": "JTSJOL",
        "notes": "非农发布前的辅助验证指标，重点看离职率与空缺比。",
    },
    # Category 3: Growth & Cross-Asset Pulse
    {
        "macro_id": "us_gdp",
        "category": "growth_cross",
        "name": "GDP 季调环比折年率",
        "frequency": "每季度",
        "enabled": False,
        "importance": "high",
        "unit": "%",
        "sensitivity_symbols": ["GOOGL", "MSFT", "SOFI", "INTC"],
        "fred_series": "GDPC1",
        "notes": "衡量宏观分子端盈利增长底盘。",
    },
    {
        "macro_id": "ism_pmi",
        "category": "growth_cross",
        "name": "ISM 制造业 & 服务业 PMI",
        "frequency": "每月月初",
        "enabled": True,
        "importance": "high",
        "unit": "",
        "sensitivity_symbols": ["INTC", "NVDA", "GOOGL", "MSFT", "SOFI"],
        "notes": "50 荣枯线是最灵敏的景气拐点指标；新订单与物价支付分项最有前瞻性。",
    },
    {
        "macro_id": "retail_sales",
        "category": "growth_cross",
        "name": "零售销售环比 (Retail Sales)",
        "frequency": "每月一次",
        "enabled": False,
        "importance": "high",
        "unit": "%",
        "sensitivity_symbols": ["GOOGL", "SOFI", "BULL"],
        "fred_series": "RSXFS",
        "notes": "消费占 GDP 约 70%，直接关系数字广告预算与消费信贷质量。",
    },
    {
        "macro_id": "umich_sentiment",
        "category": "growth_cross",
        "name": "密歇根消费者信心与通胀预期",
        "frequency": "每月两次",
        "enabled": False,
        "importance": "medium",
        "unit": "",
        "sensitivity_symbols": ["SOFI", "GOOGL", "BULL"],
        "fred_series": "UMCSENT",
        "notes": "重点看 1 年与 5 年通胀预期是否脱锚。",
    },
    {
        "macro_id": "cross_asset_vix_dxy",
        "category": "growth_cross",
        "name": "VIX 恐慌指数 / 美元 DXY / 原油黄金异动",
        "frequency": "每日实时",
        "enabled": False,
        "importance": "high",
        "unit": "",
        "sensitivity_symbols": ["BULL", "NVDA", "SOFI", "INTC"],
        "fred_series": "VIXCLS",
        "notes": "VIX 飙升 >25 时零售券商 BULL 短期成交激增，但整体成长股面临去杠杆波动。",
    },
]


def seed_if_empty(store: Storage) -> bool:
    """Initialize clean default tickers, entity links, starter triggers, and 15 macro subscriptions (zero fake demo data)."""
    if store.list_tickers():
        existing_macros = {m.macro_id for m in store.list_macro_subscriptions()}
        for item in DEFAULT_MACRO_SUBS:
            if item["macro_id"] not in existing_macros:
                store.upsert_macro_subscription(MacroSubscription(**item))
        return False

    for cfg in DEFAULT_TICKERS:
        profile = TickerProfile(
            symbol=cfg["symbol"],
            name=cfg["name"],
            status=cfg["status"],
            sector=cfg["sector"],
            default_strategy_id=cfg["default_strategy_id"],
        )
        store.upsert_ticker(profile)
        links = [
            EntityLink(
                source_symbol=cfg["symbol"],
                target_entity=target,
                relation_type=rel,
                direction_note=note,
                weight=w,
            )
            for target, rel, note, w in cfg["links"]
        ]
        store.replace_entity_links(cfg["symbol"], links)

    for item in DEFAULT_MACRO_SUBS:
        store.upsert_macro_subscription(MacroSubscription(**item))

    # Clean relative-percentage starter triggers (no hardcoded fake dollar prices)
    starter_triggers = [
        PriceTrigger(
            trigger_id="trg_nvda_pct",
            symbol="NVDA",
            rule_type="pct_change_abs",
            threshold=5.0,
            cooldown_minutes=120,
            note="Intraday move >= 5%",
        ),
        PriceTrigger(
            trigger_id="trg_googl_mos",
            symbol="GOOGL",
            rule_type="valuation_mos_gte",
            threshold=20.0,
            cooldown_minutes=360,
            note="Valuation MoS >= 20%",
        ),
        PriceTrigger(
            trigger_id="trg_msft_pct",
            symbol="MSFT",
            rule_type="pct_change_abs",
            threshold=4.0,
            cooldown_minutes=120,
            note="Intraday move >= 4%",
        ),
        PriceTrigger(
            trigger_id="trg_intc_pct",
            symbol="INTC",
            rule_type="pct_change_abs",
            threshold=6.0,
            cooldown_minutes=120,
            note="Intraday move >= 6%",
        ),
        PriceTrigger(
            trigger_id="trg_sofi_pct",
            symbol="SOFI",
            rule_type="pct_change_abs",
            threshold=5.0,
            cooldown_minutes=120,
            note="Intraday move >= 5%",
        ),
        PriceTrigger(
            trigger_id="trg_bull_pct",
            symbol="BULL",
            rule_type="pct_change_abs",
            threshold=6.0,
            cooldown_minutes=120,
            note="Intraday move >= 6%",
        ),
    ]
    for trg in starter_triggers:
        store.upsert_trigger(trg)

    return True
