"""Source ledgers and their unit economics. All rates are decimal fractions."""

from dataclasses import dataclass
from hashlib import blake2s
from typing import Callable


def decimal(units, places):
    sign = "-" if units < 0 else ""
    whole, fraction = divmod(abs(units), 10**places)
    return f"{sign}{whole}.{fraction:0{places}d}"


class Record:
    def __init__(self, slug, row):
        self.slug = slug
        self.index = row - 4

    def draw(self, field, lo, hi, places=0):
        key = f"{self.slug}:{self.index}:{field}".encode("ascii")
        n = lo + int.from_bytes(blake2s(key, digest_size=4).digest(), "big") % (hi - lo + 1)
        return decimal(n, places) if places else n


@dataclass(frozen=True)
class Model:
    slug: str
    title: str
    sheet: str
    matrix: str
    columns: tuple
    assumptions: tuple
    records: Callable
    exposure_label: str
    total_label: str
    total_col: str
    axis: str
    ticks: tuple
    scenario: str


def dcf(x):
    return (
        f"{('Energy','Water','Transit','Waste')[x.index % 4]} project {x.index+1:04}",
        x.draw("sales", 600_000, 8_500_000), x.draw("margin", 1600, 3200, 4),
        x.draw("depr", 300, 700, 4), x.draw("capex", 450, 850, 4),
        "=B{r}*(C{r}-D{r})", "=F{r}*(1-TaxRate)", "=B{r}*D{r}",
        "=B{r}*E{r}", "=B{r}*WorkingCapitalRate*GrowthRate",
        "=G{r}+H{r}-I{r}-J{r}", "=K{r}*(1+GrowthRate)", "=L{r}*(1+GrowthRate)",
        "=M{r}*(1+GrowthRate)", "=N{r}*(1+GrowthRate)", "=O{r}*(1+GrowthRate)",
        "=P{r}*(1+TerminalGrowth)/(HurdleRate-TerminalGrowth)",
        "=L{r}/(1+HurdleRate)+M{r}/(1+HurdleRate)^2+N{r}/(1+HurdleRate)^3"
        "+O{r}/(1+HurdleRate)^4+(P{r}+Q{r})/(1+HurdleRate)^5",
    )


def saas(x):
    month = x.index % 48
    return (
        f"{2019+month//12}-{1+month%12:02} channel {1+x.index//48:02}",
        x.draw("logos", 10, 180), x.draw("mrr", 85, 680), x.draw("churn", 35, 330, 4),
        x.draw("upsell", 10, 140, 4), "=B{r}*C{r}", "=B{r}*AcquisitionCost",
        "=B{r}*(1-D{r})^CohortAge", "=C{r}*(1+E{r})^CohortAge",
        "=H{r}*I{r}", "=J{r}*12", "=G{r}/(F{r}*GrossMargin)",
    )


def freight(x):
    return (
        f"Depot {x.index//40+1:02} to zone {x.index%40+1:02}",
        x.draw("km", 45, 2800), x.draw("tonnes", 35, 240, 1),
        x.draw("linehaul", 82, 231, 2), x.draw("tolls", 0, 230),
        "=B{r}*D{r}", "=F{r}*FuelSurcharge", "=C{r}*HandlingPerTonne",
        "=MAX(MinimumCharge,F{r}+G{r}+H{r}+E{r})", "=I{r}/C{r}",
        "=I{r}/(B{r}*C{r})",
    )


def waterfall(x):
    series = x.index % 5
    cls = ("Common", "Seed", "Series A", "Series B", "Series C")[series]
    return (
        f"{cls} lot {1+x.index//5:03}", x.draw("shares", 1000, 30_000),
        ("0", "0.15", "0.65", "2.20", "5.50")[series],
        ("0", "1", "1", "1", "1.25")[series], x.draw("withhold", 0, 1800, 4),
        "=B{r}*C{r}*D{r}", "=B{r}/Sheet1!$B$3", "=F{r}*Sheet1!$B$12",
        "=G{r}*Sheet1!$B$13", "=H{r}+I{r}", "=J{r}*E{r}", "=J{r}-K{r}",
    )


def inventory(x):
    return (
        f"SKU-{10000+x.index//5} DC-{1+x.index%5}",
        x.draw("opening", 125, 460), x.draw("received", 70, 195),
        x.draw("issued", 35, 180), x.draw("book cost", 400, 9500, 2),
        "=B{r}+C{r}-D{r}", x.draw("receipt cost", 420, 9900, 2),
        "=(B{r}*E{r}+C{r}*G{r})/(B{r}+C{r})", "=D{r}*H{r}", "=F{r}*H{r}",
        "=MAX(0,(SafetyDays+LeadDays)*D{r}/PeriodDays-F{r})",
    )


def statements(x):
    sales = x.draw("sales", 1_000_000, 30_000_000)
    return (
        f"{('North','South','West','East')[x.index%4]} affiliate {1+x.index//4:03}",
        sales, sales * x.draw("opex bp", 4800, 8400) // 10_000,
        sales * x.draw("depr bp", 100, 370) // 10_000,
        sales * x.draw("interest bp", 50, 140) // 10_000,
        "=B{r}-C{r}-D{r}-E{r}", "=MAX(0,F{r}*StatutoryTax)", "=F{r}-G{r}",
        sales * x.draw("capex bp", 300, 1200) // 10_000,
        sales * x.draw("receivables bp", -100, 600) // 10_000,
        "=H{r}+D{r}-J{r}", "=-I{r}", "=K{r}+L{r}", "=I{r}-D{r}",
    )


def budget(x):
    return (
        f"CC-{1+x.index//20:02} expense {5000+x.index%20}",
        x.draw("planned units", 25, 860), x.draw("budget rate", 980, 24200, 2),
        x.draw("actual units", 20, 910), x.draw("actual rate", 890, 26250, 2),
        "=B{r}*C{r}*PlanFx", "=D{r}*E{r}*CloseFx", "=(D{r}-B{r})*C{r}*PlanFx",
        "=D{r}*(E{r}-C{r})*PlanFx", "=D{r}*E{r}*(CloseFx-PlanFx)", "=G{r}-F{r}",
        "=IF(ABS(K{r})>ReviewThreshold,K{r},0)",
    )


def loans(x):
    return (
        f"{('Equipment','Auto','Property')[x.index%3]} note {29000+x.index}",
        x.draw("principal", 18_000, 680_000), x.draw("rate", 170, 1100, 4),
        "=(C{r}+ServicingSpread)/12", x.draw("months", 12, 180),
        "=B{r}*D{r}/(1-(1+D{r})^(-E{r}))", "=D{r}*B{r}", "=F{r}-G{r}",
        "=B{r}-H{r}", "=I{r}*PrepayRate", "=I{r}-J{r}", "=K{r}*ReserveRate",
    )


def payroll(x):
    return (
        f"Employee {45000+x.index} pay group {1+x.index%8}",
        x.draw("regular hours", 52, 80), x.draw("wage", 1475, 5750, 2),
        x.draw("overtime", 0, 16), x.draw("withholding", 750, 2750, 4),
        "=B{r}*C{r}+D{r}*C{r}*OvertimeFactor", "=F{r}*RetirementRate",
        "=(F{r}-G{r})*E{r}", "=F{r}-G{r}-H{r}", "=F{r}*EmployerTaxRate",
        "=F{r}+J{r}",
    )


def pricing(x):
    return (
        f"Quote {2800+x.index//8} line {1+x.index%8}", x.draw("volume", 2, 650),
        x.draw("cost", 1100, 4000, 2), x.draw("list", 5500, 12500, 2),
        x.draw("discount", 0, 2200, 4), "=D{r}*(1-E{r})", "=B{r}*F{r}",
        "=B{r}*C{r}*(1+ScrapRate)", "=B{r}*FreightPerUnit+G{r}*CommissionRate",
        "=G{r}-H{r}-I{r}", "=J{r}/G{r}",
    )


def ticks(lo, step, places=0):
    return tuple(decimal(lo+step*i, places) if places else lo+step*i for i in range(12))


MODELS = (
    Model("dcf", "Operating project DCF - five-year FCFF and perpetuity", "Projects", "WaccSensitivity",
          ("Business unit", "Sales", "EBITDA margin", "Depreciation / sales", "Capex / sales",
           "EBIT", "NOPAT", "D&A", "Maintenance capex", "Working capital investment",
           "Base unlevered FCF", "FCF year 1", "FCF year 2", "FCF year 3", "FCF year 4",
           "FCF year 5", "Terminal value", "Enterprise value"),
          (("TaxRate", "0.235"), ("WorkingCapitalRate", "0.13"), ("GrowthRate", "0.063"),
           ("HurdleRate", "0.093"), ("TerminalGrowth", "0.021")),
          dcf, "Run-rate sales", "Going concern enterprise value", "R",
          "Discount rate", ticks(65, 5, 3),
          "=Projects!$L{r}/(1+{c}$3)+Projects!$M{r}/(1+{c}$3)^2"
          "+Projects!$N{r}/(1+{c}$3)^3+Projects!$O{r}/(1+{c}$3)^4"
          "+(Projects!$P{r}+Projects!$P{r}*(1+TerminalGrowth)/({c}$3-TerminalGrowth))/(1+{c}$3)^5"),
    Model("saas-cohort", "Customer acquisition vintages - revenue retention", "Vintages", "AgeCurves",
          ("Acquisition cohort", "Initial logos", "Opening ARPA", "Monthly logo churn",
           "Monthly account expansion", "Opening MRR", "Acquisition spend", "Retained logos",
           "Retained ARPA", "Retained MRR", "Retained ARR", "CAC payback months"),
          (("AcquisitionCost", "1800"), ("CohortAge", "12"), ("GrossMargin", "0.77")),
          saas, "Logos acquired", "Age-normalized retained ARR", "K",
          "Months since acquisition", ticks(3, 3),
          "=Vintages!$F{r}*((1-Vintages!$D{r})*(1+Vintages!$E{r}))^{c}$3"),
    Model("freight-tariff", "Road freight lane tariff matrix", "Lanes", "FuelQuotes",
          ("Origin / destination", "Loaded km", "Payload tonnes", "Tariff per km", "Road tolls",
           "Line haul", "Fuel recovery", "Handling", "Quoted charge", "Charge per tonne",
           "Charge per tonne-km"),
          (("FuelSurcharge", "0.184"), ("HandlingPerTonne", "13.45"), ("MinimumCharge", "275")),
          freight, "Network loaded km (one load per lane)", "Network invoice at quoted tariffs", "I",
          "Fuel surcharge", ticks(8, 2, 2),
          "=MAX(MinimumCharge,Lanes!$F{r}*(1+{c}$3)+Lanes!$H{r}+Lanes!$E{r})"),
    Model("cap-table-waterfall", "Uncapped participating preferred - pari passu waterfall",
          "Lots", "ExitCases",
          ("Security / holder", "Fully diluted shares", "Issue price", "Preference multiple",
           "Withholding rate", "Liquidation claim", "Ownership", "Preference paid",
           "Residual share", "Gross proceeds", "Withholding", "Net distribution"),
          (("ExitValue", "120000000"), ("DealFees", "1800000"), ("SeniorDebt", "14400000")),
          waterfall, "Fully diluted shares outstanding", "Total preference stack", "F",
          "Gross exit value", ticks(16_000_000, 15_000_000),
          "=Lots!$F{r}*MIN(1,MAX(0,{c}$3-DealFees-SeniorDebt)/Sheet1!$B$4)"
          "+Lots!$G{r}*MAX(0,{c}$3-DealFees-SeniorDebt-Sheet1!$B$4)"),
    Model("inventory-ledger", "Inventory period close - weighted average", "Stock", "Coverage",
          ("SKU / location", "Opening units", "Receipts", "Issues", "Opening unit cost",
           "Closing units", "Receipt unit cost", "Weighted unit cost", "Cost issued",
           "Closing carrying value", "Reorder quantity"),
          (("SafetyDays", "18"), ("LeadDays", "14"), ("PeriodDays", "28")),
          inventory, "Opening units", "Closing stock at weighted cost", "J",
          "Procurement lead days", ticks(4, 3),
          "=MAX(0,({c}$3+SafetyDays)*Stock!$D{r}/PeriodDays-Stock!$F{r})"),
    Model("three-statement", "Consolidated income, cash flow and balance sheet", "Affiliates", "TaxCases",
          ("Legal entity", "Sales", "Operating expense", "Depreciation", "Interest expense",
           "Pretax income", "Current tax", "Net income", "Fixed asset additions", "Change in A/R",
           "Operating cash flow", "Investing cash flow", "Change in cash", "Change in net PPE"),
          (("StatutoryTax", "0.24"), ("OpeningCash", "300000000"), ("OpeningDebt", "460000000")),
          statements, "Consolidated sales", "Consolidated net income", "H",
          "Effective tax rate", ticks(150, 15, 3),
          "=Affiliates!$F{r}-MAX(0,Affiliates!$F{r}*{c}$3)"),
    Model("budget-vs-actuals", "Departmental spend - volume, rate and FX bridge", "CostCenters", "FxBridge",
          ("Local cost center / GL", "Plan units", "Plan local rate", "Actual units",
           "Actual local rate", "Budget in USD", "Actual in USD", "Volume variance",
           "Rate variance", "Currency variance", "Unfavorable spend variance", "Review amount"),
          (("PlanFx", "1.08"), ("CloseFx", "1.11"), ("ReviewThreshold", "7500")),
          budget, "Planned service units", "Total unfavorable variance (USD)", "K",
          "USD per local currency", ticks(90, 3, 2),
          "=CostCenters!$D{r}*CostCenters!$E{r}*{c}$3-CostCenters!$F{r}"),
    Model("loan-amortization", "Installment loan servicing - next payment and principal runoff",
          "Notes", "Paydown",
          ("Borrower / facility", "Opening principal", "Annual coupon", "Monthly rate",
           "Remaining months", "Level installment", "Current interest", "Scheduled principal",
           "Post-payment balance", "Extra principal", "Closing balance", "Credit reserve"),
          (("ServicingSpread", "0.0025"), ("PrepayRate", "0.0075"), ("ReserveRate", "0.018")),
          loans, "Principal outstanding", "Monthly scheduled installments", "F",
          "Future scheduled month (before prepayments)", ticks(1, 1),
          "=MAX(0,Notes!$B{r}*(1+Notes!$D{r})^{c}$3"
          "-Notes!$F{r}*((1+Notes!$D{r})^{c}$3-1)/Notes!$D{r})"),
    Model("payroll-register", "Biweekly payroll register - employer burden and net pay", "PayRuns", "Overtime",
          ("Employee / pay group", "Straight time hours", "Hourly wage", "Overtime hours",
           "Withholding rate", "Gross wages", "Pretax retirement", "Income tax withholding",
           "Net paycheck", "Employer payroll taxes", "Employer cost"),
          (("OvertimeFactor", "1.5"), ("RetirementRate", "0.045"), ("EmployerTaxRate", "0.0765")),
          payroll, "Regular paid hours", "Gross payroll expense including employer taxes", "K",
          "Overtime hours per employee", ticks(0, 2),
          "=(PayRuns!$B{r}+{c}$3*OvertimeFactor)*PayRuns!$C{r}*(1+EmployerTaxRate)"),
    Model("pricing-calculator", "Quote desk - landed contribution after channel commission",
          "QuoteLines", "Discounts",
          ("Quote / item", "Order units", "Standard unit cost", "List unit price",
           "Contract discount", "Realized unit price", "Net sales", "Variable cost with scrap",
           "Shipping and commission", "Contribution", "Contribution margin"),
          (("ScrapRate", "0.026"), ("FreightPerUnit", "2.6"), ("CommissionRate", "0.042")),
          pricing, "Quoted units", "Portfolio contribution", "J",
          "Discount to list", ticks(0, 3, 2),
          "=QuoteLines!$B{r}*(QuoteLines!$D{r}*(1-{c}$3)*(1-CommissionRate)"
          "-QuoteLines!$C{r}*(1+ScrapRate)-FreightPerUnit)"),
)
