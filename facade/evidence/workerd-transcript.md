# MCP session transcript (full) workbook=demo-1796931034 url=http://127.0.0.1:8787/mcp/demo-1796931034 at 2026-12-10T19:30:38.630Z

connected: server={"name":"chiselkit-facade","version":"0.0.1"} caps={"tools":{"listChanged":false}} (69.92 ms, first contact incl. DO cold start)

→ tools/list (46.3 ms)
← 5 tools: set_growth_assumptions, set_margin_assumptions, set_discount_rate, get_valuation, explain_valuation
  PASS tool set is exactly the 5 domain tools: explain_valuation,get_valuation,set_discount_rate,set_growth_assumptions,set_margin_assumptions
  PASS raw tool set_cell absent from tools/list
  PASS raw tool apply_batch absent from tools/list
  PASS raw tool get_cell absent from tools/list
  PASS raw tool cell_value absent from tools/list
  PASS every tool has an object inputSchema

## Domain tools

→ tools/call get_valuation {}
← (11.4 ms, do;dur=4.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "enterprise_value=2827.2, equity_value=2577.2, value_per_share=25.7718, pv_explicit_fcf=660.7, pv_terminal_value=2166.4, terminal_value_share=0.7663, implied_exit_multiple=10.7184"
  }
 ],
 "structuredContent": {
  "kpis": {
   "enterprise_value": {
    "value": 2827.179587692309,
    "unit": "USD_m"
   },
   "equity_value": {
    "value": 2577.179587692309,
    "unit": "USD_m"
   },
   "value_per_share": {
    "value": 25.77179587692309,
    "unit": "USD"
   },
   "pv_explicit_fcf": {
    "value": 660.7352075095396,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "value": 2166.4443801827692,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "value": 0.7662917451774381,
    "unit": "ratio"
   },
   "implied_exit_multiple": {
    "value": 10.718428396999823,
    "unit": "x"
   }
  },
  "inputs": {
   "ebit_margin": {
    "value": [
     0.18,
     0.19,
     0.2,
     0.21,
     0.21
    ],
    "unit": "ratio"
   },
   "revenue_growth": {
    "value": [
     0.12,
     0.1,
     0.08,
     0.06,
     0.05
    ],
    "unit": "ratio"
   },
   "tax_rate": {
    "value": 0.25,
    "unit": "ratio"
   },
   "terminal_growth": {
    "value": 0.025,
    "unit": "ratio"
   },
   "wacc": {
    "value": 0.09,
    "unit": "ratio"
   }
  }
 }
}
```
  PASS get_valuation ok with structuredContent

→ tools/call set_growth_assumptions {"revenue_growth":[0.11,0.09,0.07,0.05,0.04],"terminal_growth":0.02}
← (20.0 ms, do;dur=3.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "tx 2: enterprise_value 2827.2 -> 2569.9; equity_value 2577.2 -> 2319.9; fcf [5 values] -> [5 values]; implied_exit_multiple 10.7184 -> 9.9678; pv_explicit_fcf 660.7 -> 646.6; pv_terminal_value 2166.4 -> 1923.3; terminal_value_share 0.7663 -> 0.7484; value_per_share 25.7718 -> 23.1986"
  }
 ],
 "structuredContent": {
  "tx_id": 2,
  "applied": {
   "revenue_growth": [
    0.11,
    0.09,
    0.07,
    0.05,
    0.04
   ],
   "terminal_growth": 0.02
  },
  "moved": {
   "enterprise_value": {
    "before": 2827.179587692309,
    "after": 2569.8624818440358,
    "delta": -257.31710584827306,
    "unit": "USD_m"
   },
   "equity_value": {
    "before": 2577.179587692309,
    "after": 2319.8624818440358,
    "delta": -257.31710584827306,
    "unit": "USD_m"
   },
   "fcf": {
    "before": [
     128,
     152.04000000000002,
     176.42239999999995,
     200.04969600000007,
     211.38274080000005
    ],
    "after": [
     127.75,
     150.32175,
     172.77372000000005,
     194.02712587500002,
     203.08280391000002
    ],
    "unit": "USD_m",
    "labels": [
     "FY2027",
     "FY2028",
     "FY2029",
     "FY2030",
     "FY2031"
    ]
   },
   "implied_exit_multiple": {
    "before": 10.718428396999823,
    "after": 9.967817896389327,
    "delta": -0.7506105006104953,
    "unit": "x"
   },
   "pv_explicit_fcf": {
    "before": 660.7352075095396,
    "after": 646.5812526418505,
    "delta": -14.153954867689094,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "before": 2166.4443801827692,
    "after": 1923.2812292021852,
    "delta": -243.16315098058408,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "before": 0.7662917451774381,
    "after": 0.7483985010054357,
    "delta": -0.017893244172002443,
    "unit": "ratio"
   },
   "value_per_share": {
    "before": 25.77179587692309,
    "after": 23.198624818440358,
    "delta": -2.573171058482732,
    "unit": "USD"
   }
  }
 }
}
```
  PASS set_growth_assumptions ok

→ tools/call set_margin_assumptions {"ebit_margin":[0.19,0.2,0.21,0.22,0.22],"tax_rate":0.24}
← (9.8 ms, do;dur=2.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "tx 3: enterprise_value 2569.9 -> 2746.8; equity_value 2319.9 -> 2496.8; fcf [5 values] -> [5 values]; implied_exit_multiple 9.9678 -> 10.1572; pv_explicit_fcf 646.6 -> 693.7; pv_terminal_value 1923.3 -> 2053.1; terminal_value_share 0.7484 -> 0.7475; value_per_share 23.1986 -> 24.9683"
  }
 ],
 "structuredContent": {
  "tx_id": 3,
  "applied": {
   "ebit_margin": [
    0.19,
    0.2,
    0.21,
    0.22,
    0.22
   ],
   "tax_rate": 0.24
  },
  "moved": {
   "enterprise_value": {
    "before": 2569.8624818440358,
    "after": 2746.82587895715,
    "delta": 176.9633971131143,
    "unit": "USD_m"
   },
   "equity_value": {
    "before": 2319.8624818440358,
    "after": 2496.82587895715,
    "delta": 176.9633971131143,
    "unit": "USD_m"
   },
   "fcf": {
    "before": [
     127.75,
     150.32175,
     172.77372000000005,
     194.02712587500002,
     203.08280391000002
    ],
    "after": [
     138.184,
     161.81580000000002,
     185.2018128,
     207.21255558000001,
     216.7956508032
    ],
    "unit": "USD_m",
    "labels": [
     "FY2027",
     "FY2028",
     "FY2029",
     "FY2030",
     "FY2031"
    ]
   },
   "implied_exit_multiple": {
    "before": 9.967817896389327,
    "after": 10.157202797202798,
    "delta": 0.18938490081347048,
    "unit": "x"
   },
   "pv_explicit_fcf": {
    "before": 646.5812526418505,
    "after": 693.6781099946462,
    "delta": 47.09685735279572,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "before": 1923.2812292021852,
    "after": 2053.147768962504,
    "delta": 129.8665397603188,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "before": 0.7483985010054357,
    "after": 0.7474619285813612,
    "delta": -0.0009365724240745221,
    "unit": "ratio"
   },
   "value_per_share": {
    "before": 23.198624818440358,
    "after": 24.9682587895715,
    "delta": 1.7696339711311424,
    "unit": "USD"
   }
  }
 }
}
```
  PASS set_margin_assumptions ok

→ tools/call set_discount_rate {"wacc_percent":8.5}
← (11.0 ms, do;dur=4.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "tx 4: enterprise_value 2746.8 -> 2966.0; equity_value 2496.8 -> 2716.0; implied_exit_multiple 10.1572 -> 10.9385; pv_explicit_fcf 693.7 -> 703.5; pv_terminal_value 2053.1 -> 2262.5; terminal_value_share 0.7475 -> 0.7628; value_per_share 24.9683 -> 27.1601"
  }
 ],
 "structuredContent": {
  "tx_id": 4,
  "applied": {
   "wacc_percent": 8.5
  },
  "moved": {
   "enterprise_value": {
    "before": 2746.82587895715,
    "after": 2966.0085482617096,
    "delta": 219.18266930455957,
    "unit": "USD_m"
   },
   "equity_value": {
    "before": 2496.82587895715,
    "after": 2716.0085482617096,
    "delta": 219.18266930455957,
    "unit": "USD_m"
   },
   "implied_exit_multiple": {
    "before": 10.157202797202798,
    "after": 10.93852608929532,
    "delta": 0.781323292092523,
    "unit": "x"
   },
   "pv_explicit_fcf": {
    "before": 693.6781099946462,
    "after": 703.5080180676134,
    "delta": 9.829908072967214,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "before": 2053.147768962504,
    "after": 2262.5005301940964,
    "delta": 209.35276123159247,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "before": 0.7474619285813612,
    "after": 0.7628098481105462,
    "delta": 0.015347919529185017,
    "unit": "ratio"
   },
   "value_per_share": {
    "before": 24.9682587895715,
    "after": 27.160085482617095,
    "delta": 2.191826693045595,
    "unit": "USD"
   }
  }
 }
}
```
  PASS set_discount_rate ok

→ tools/call explain_valuation {"kpi":"value_per_share"}
← (10.0 ms, do;dur=4.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "value_per_share = 27.1601 depends on 5 declared input(s) via enterprise_value, equity_value, fcf, pv_explicit_fcf, pv_terminal_value and 11 undeclared constant(s)"
  }
 ],
 "structuredContent": {
  "kpi": "value_per_share",
  "value": 27.160085482617095,
  "unit": "USD",
  "drivers": [
   {
    "input": "ebit_margin",
    "value": [
     0.19,
     0.2,
     0.21,
     0.22,
     0.22
    ],
    "unit": "ratio",
    "cells_used": 5,
    "settable": [
     "set_margin_assumptions"
    ]
   },
   {
    "input": "revenue_growth",
    "value": [
     0.11,
     0.09,
     0.07,
     0.05,
     0.04
    ],
    "unit": "ratio",
    "cells_used": 5,
    "settable": [
     "set_growth_assumptions"
    ]
   },
   {
    "input": "tax_rate",
    "value": 0.24,
    "unit": "ratio",
    "cells_used": 1,
    "settable": [
     "set_margin_assumptions"
    ]
   },
   {
    "input": "terminal_growth",
    "value": 0.02,
    "unit": "ratio",
    "cells_used": 1,
    "settable": [
     "set_growth_assumptions"
    ]
   },
   {
    "input": "wacc",
    "value": 0.085,
    "unit": "ratio",
    "cells_used": 1,
    "settable": [
     "set_discount_rate"
    ]
   }
  ],
  "via": [
   "enterprise_value",
   "equity_value",
   "fcf",
   "pv_explicit_fcf",
   "pv_terminal_value"
  ],
  "constants": [
   {
    "ref": "Assumptions!C17",
    "value": 100,
    "label": "Diluted shares (m)",
    "authored": "100"
   },
   {
    "ref": "Assumptions!C16",
    "value": 250,
    "label": "Net debt",
    "authored": "250"
   },
   {
    "ref": "Assumptions!C4",
    "value": 2027,
    "label": "Fiscal year",
    "authored": "2027"
   },
   {
    "ref": "Assumptions!C8",
    "value": 0.04,
    "label": "D&A % revenue",
    "authored": "0.04"
   },
   {
    "ref": "Assumptions!C9",
    "value": 0.05,
    "label": "Capex % revenue",
    "authored": "0.05"
   },
   {
    "ref": "Assumptions!C15",
    "value": 1000,
    "label": "Base revenue FY2026",
    "authored": "1000"
   },
   {
    "ref": "Assumptions!C10",
    "value": 0.1,
    "label": "NWC % incremental revenue",
    "authored": "0.1"
   },
   {
    "ref": "Assumptions!G4",
    "value": 2031,
    "label": "Fiscal year",
    "authored": "2031"
   },
   {
    "ref": "Assumptions!D4",
    "value": 2028,
    "label": "Fiscal year",
    "authored": "2028"
   },
   {
    "ref": "Assumptions!E4",
    "value": 2029,
    "label": "Fiscal year",
    "authored": "2029"
   },
   {
    "ref": "Assum …[+6910 chars]
```
  PASS explain_valuation ok

→ tools/call get_valuation {}
← (7.5 ms, do;dur=1.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "enterprise_value=2966.0, equity_value=2716.0, value_per_share=27.1601, pv_explicit_fcf=703.5, pv_terminal_value=2262.5, terminal_value_share=0.7628, implied_exit_multiple=10.9385"
  }
 ],
 "structuredContent": {
  "kpis": {
   "enterprise_value": {
    "value": 2966.0085482617096,
    "unit": "USD_m"
   },
   "equity_value": {
    "value": 2716.0085482617096,
    "unit": "USD_m"
   },
   "value_per_share": {
    "value": 27.160085482617095,
    "unit": "USD"
   },
   "pv_explicit_fcf": {
    "value": 703.5080180676134,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "value": 2262.5005301940964,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "value": 0.7628098481105462,
    "unit": "ratio"
   },
   "implied_exit_multiple": {
    "value": 10.93852608929532,
    "unit": "x"
   }
  },
  "inputs": {
   "ebit_margin": {
    "value": [
     0.19,
     0.2,
     0.21,
     0.22,
     0.22
    ],
    "unit": "ratio"
   },
   "revenue_growth": {
    "value": [
     0.11,
     0.09,
     0.07,
     0.05,
     0.04
    ],
    "unit": "ratio"
   },
   "tax_rate": {
    "value": 0.24,
    "unit": "ratio"
   },
   "terminal_growth": {
    "value": 0.02,
    "unit": "ratio"
   },
   "wacc": {
    "value": 0.085,
    "unit": "ratio"
   }
  }
 }
}
```
  PASS valuation changed after the updates

## Raw mutation must be impossible

→ tools/call set_cell {"sheet":"Assumptions","cell":"C12","value":0.5}
← (9.2 ms) JSON-RPC error code=-32602 message="MCP error -32602: Unknown tool: set_cell"
  PASS set_cell rejected with JSON-RPC -32602 Unknown tool

→ tools/call apply_batch {"edits":[{"op":"set","sheet_id":2,"row":12,"col":3,"input":"0.5"}]}
← (7.6 ms) JSON-RPC error code=-32602 message="MCP error -32602: Unknown tool: apply_batch"
  PASS apply_batch rejected with JSON-RPC -32602 Unknown tool

→ tools/call get_cell {"ref":"Assumptions!C12"}
← (6.3 ms) JSON-RPC error code=-32602 message="MCP error -32602: Unknown tool: get_cell"
  PASS get_cell rejected with JSON-RPC -32602 Unknown tool

→ tools/call cell_value {"ref":"Valuation!C10"}
← (6.8 ms) JSON-RPC error code=-32602 message="MCP error -32602: Unknown tool: cell_value"
  PASS cell_value rejected with JSON-RPC -32602 Unknown tool

→ tools/call set_discount_rate {"wacc_percent":9,"ref":"Assumptions!C12","cell":"C12","formula":"=1"}
← (5.8 ms, do;dur=1.000) isError=true
```json
{
 "content": [
  {
   "type": "text",
   "text": "invalid_params: unknown parameter 'ref'; expected one of [\"wacc_percent\"]"
  }
 ]
}
```
  PASS extra properties (ref/cell/formula) on a domain tool are rejected

## Validation

→ tools/call set_discount_rate {"wacc_percent":95}
← (7.2 ms, do;dur=1.000) isError=true
```json
{
 "content": [
  {
   "type": "text",
   "text": "invalid_params: 'wacc_percent' = 95 is above the maximum 30"
  }
 ]
}
```
  PASS set_discount_rate wacc_percent=95 (out of range) -> isError

→ tools/call set_discount_rate {"wacc_percent":0.5}
← (6.2 ms, do;dur=1.000) isError=true
```json
{
 "content": [
  {
   "type": "text",
   "text": "invalid_params: 'wacc_percent' = 0.5 is below the minimum 2"
  }
 ]
}
```
  PASS set_discount_rate wacc_percent=0.5 (out of range) -> isError

→ tools/call set_discount_rate {"wacc_percent":"nine"}
← (5.8 ms, do;dur=1.000) isError=true
```json
{
 "content": [
  {
   "type": "text",
   "text": "invalid_params: 'wacc_percent' must be a finite number"
  }
 ]
}
```
  PASS set_discount_rate wacc_percent="nine" -> isError

→ tools/call set_discount_rate {}
← (5.7 ms, do;dur=0.000) isError=true
```json
{
 "content": [
  {
   "type": "text",
   "text": "invalid_params: pass at least one parameter"
  }
 ]
}
```
  PASS set_discount_rate missing required -> isError

→ tools/call set_discount_rate {"wacc_percent":5.5}
← (7.2 ms, do;dur=3.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "tx 5: enterprise_value 2966.0 -> 5601.4; equity_value 2716.0 -> 5351.4; implied_exit_multiple 10.9385 -> 20.3144; pv_explicit_fcf 703.5 -> 767.2; pv_terminal_value 2262.5 -> 4834.2; terminal_value_share 0.7628 -> 0.8630; value_per_share 27.1601 -> 53.5138"
  }
 ],
 "structuredContent": {
  "tx_id": 5,
  "applied": {
   "wacc_percent": 5.5
  },
  "moved": {
   "enterprise_value": {
    "before": 2966.0085482617096,
    "after": 5601.380564280134,
    "delta": 2635.372016018425,
    "unit": "USD_m"
   },
   "equity_value": {
    "before": 2716.0085482617096,
    "after": 5351.380564280134,
    "delta": 2635.372016018425,
    "unit": "USD_m"
   },
   "implied_exit_multiple": {
    "before": 10.93852608929532,
    "after": 20.314405594405592,
    "delta": 9.375879505110271,
    "unit": "x"
   },
   "pv_explicit_fcf": {
    "before": 703.5080180676134,
    "after": 767.2275300889555,
    "delta": 63.7195120213421,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "before": 2262.5005301940964,
    "after": 4834.153034191178,
    "delta": 2571.652503997082,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "before": 0.7628098481105462,
    "after": 0.8630288513189861,
    "delta": 0.1002190032084399,
    "unit": "ratio"
   },
   "value_per_share": {
    "before": 27.160085482617095,
    "after": 53.513805642801344,
    "delta": 26.35372016018425,
    "unit": "USD"
   }
  }
 }
}
```

→ tools/call set_growth_assumptions {"terminal_growth":0.05}
← (4.8 ms, do;dur=1.000) isError=true
```json
{
 "content": [
  {
   "type": "text",
   "text": "constraint_violation: WACC must exceed terminal growth by at least 1 point. (wacc = 0.055, terminal_growth = 0.05); nothing was changed"
  }
 ]
}
```
  PASS terminal_growth 0.05 with WACC 5.5% -> constraint_violation

→ tools/call get_valuation {}
← (5.0 ms, do;dur=1.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "enterprise_value=5601.4, equity_value=5351.4, value_per_share=53.5138, pv_explicit_fcf=767.2, pv_terminal_value=4834.2, terminal_value_share=0.8630, implied_exit_multiple=20.3144"
  }
 ],
 "structuredContent": {
  "kpis": {
   "enterprise_value": {
    "value": 5601.380564280134,
    "unit": "USD_m"
   },
   "equity_value": {
    "value": 5351.380564280134,
    "unit": "USD_m"
   },
   "value_per_share": {
    "value": 53.513805642801344,
    "unit": "USD"
   },
   "pv_explicit_fcf": {
    "value": 767.2275300889555,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "value": 4834.153034191178,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "value": 0.8630288513189861,
    "unit": "ratio"
   },
   "implied_exit_multiple": {
    "value": 20.314405594405592,
    "unit": "x"
   }
  },
  "inputs": {
   "ebit_margin": {
    "value": [
     0.19,
     0.2,
     0.21,
     0.22,
     0.22
    ],
    "unit": "ratio"
   },
   "revenue_growth": {
    "value": [
     0.11,
     0.09,
     0.07,
     0.05,
     0.04
    ],
    "unit": "ratio"
   },
   "tax_rate": {
    "value": 0.24,
    "unit": "ratio"
   },
   "terminal_growth": {
    "value": 0.02,
    "unit": "ratio"
   },
   "wacc": {
    "value": 0.055,
    "unit": "ratio"
   }
  }
 }
}
```

→ tools/call set_discount_rate {"wacc_percent":8.5}
← (5.6 ms, do;dur=2.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "tx 6: enterprise_value 5601.4 -> 2966.0; equity_value 5351.4 -> 2716.0; implied_exit_multiple 20.3144 -> 10.9385; pv_explicit_fcf 767.2 -> 703.5; pv_terminal_value 4834.2 -> 2262.5; terminal_value_share 0.8630 -> 0.7628; value_per_share 53.5138 -> 27.1601"
  }
 ],
 "structuredContent": {
  "tx_id": 6,
  "applied": {
   "wacc_percent": 8.5
  },
  "moved": {
   "enterprise_value": {
    "before": 5601.380564280134,
    "after": 2966.0085482617096,
    "delta": -2635.372016018425,
    "unit": "USD_m"
   },
   "equity_value": {
    "before": 5351.380564280134,
    "after": 2716.0085482617096,
    "delta": -2635.372016018425,
    "unit": "USD_m"
   },
   "implied_exit_multiple": {
    "before": 20.314405594405592,
    "after": 10.93852608929532,
    "delta": -9.375879505110271,
    "unit": "x"
   },
   "pv_explicit_fcf": {
    "before": 767.2275300889555,
    "after": 703.5080180676134,
    "delta": -63.7195120213421,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "before": 4834.153034191178,
    "after": 2262.5005301940964,
    "delta": -2571.652503997082,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "before": 0.8630288513189861,
    "after": 0.7628098481105462,
    "delta": -0.1002190032084399,
    "unit": "ratio"
   },
   "value_per_share": {
    "before": 53.513805642801344,
    "after": 27.160085482617095,
    "delta": -26.35372016018425,
    "unit": "USD"
   }
  }
 }
}
```

→ tools/call get_valuation {}
← (4.8 ms, do;dur=1.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "enterprise_value=2966.0, equity_value=2716.0, value_per_share=27.1601, pv_explicit_fcf=703.5, pv_terminal_value=2262.5, terminal_value_share=0.7628, implied_exit_multiple=10.9385"
  }
 ],
 "structuredContent": {
  "kpis": {
   "enterprise_value": {
    "value": 2966.0085482617096,
    "unit": "USD_m"
   },
   "equity_value": {
    "value": 2716.0085482617096,
    "unit": "USD_m"
   },
   "value_per_share": {
    "value": 27.160085482617095,
    "unit": "USD"
   },
   "pv_explicit_fcf": {
    "value": 703.5080180676134,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "value": 2262.5005301940964,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "value": 0.7628098481105462,
    "unit": "ratio"
   },
   "implied_exit_multiple": {
    "value": 10.93852608929532,
    "unit": "x"
   }
  },
  "inputs": {
   "ebit_margin": {
    "value": [
     0.19,
     0.2,
     0.21,
     0.22,
     0.22
    ],
    "unit": "ratio"
   },
   "revenue_growth": {
    "value": [
     0.11,
     0.09,
     0.07,
     0.05,
     0.04
    ],
    "unit": "ratio"
   },
   "tax_rate": {
    "value": 0.24,
    "unit": "ratio"
   },
   "terminal_growth": {
    "value": 0.02,
    "unit": "ratio"
   },
   "wacc": {
    "value": 0.085,
    "unit": "ratio"
   }
  }
 }
}
```
  PASS valuation moved after WACC 5.5 -> 8.5 (rejected constraint left state unchanged before)

## Latency (60 calls each)
client round-trip ms: {"get_valuation":{"n":60,"p50":4.37,"p95":6.03,"max":7.58,"mean":4.5},"set_discount_rate":{"n":60,"p50":5.51,"p95":7.57,"max":10.67,"mean":5.75},"explain_valuation":{"n":60,"p50":5.4,"p95":8.76,"max":12.31,"mean":5.87}}
in-DO handler ms (server-timing): {"get_valuation":{"n":60,"p50":1,"p95":1,"max":2,"mean":0.65},"set_discount_rate":{"n":60,"p50":1,"p95":3,"max":5,"mean":1.48},"explain_valuation":{"n":60,"p50":2,"p95":3,"max":7,"mean":1.82}}

→ tools/call set_discount_rate {"wacc_percent":8.25}
← (4.7 ms, do;dur=0.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "tx 67: enterprise_value 2746.8 -> 3088.8; equity_value 2496.8 -> 2838.8; implied_exit_multiple 10.1572 -> 11.3761; pv_explicit_fcf 693.7 -> 708.5; pv_terminal_value 2053.1 -> 2380.3; terminal_value_share 0.7475 -> 0.7706; value_per_share 24.9683 -> 28.3880"
  }
 ],
 "structuredContent": {
  "tx_id": 67,
  "applied": {
   "wacc_percent": 8.25
  },
  "moved": {
   "enterprise_value": {
    "before": 2746.82587895715,
    "after": 3088.800565838983,
    "delta": 341.9746868818329,
    "unit": "USD_m"
   },
   "equity_value": {
    "before": 2496.82587895715,
    "after": 2838.800565838983,
    "delta": 341.9746868818329,
    "unit": "USD_m"
   },
   "implied_exit_multiple": {
    "before": 10.157202797202798,
    "after": 11.376067132867133,
    "delta": 1.2188643356643354,
    "unit": "x"
   },
   "pv_explicit_fcf": {
    "before": 693.6781099946462,
    "after": 708.503316476749,
    "delta": 14.825206482102772,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "before": 2053.147768962504,
    "after": 2380.2972493622337,
    "delta": 327.1494803997298,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "before": 0.7474619285813612,
    "after": 0.7706218639323822,
    "delta": 0.02315993535102101,
    "unit": "ratio"
   },
   "value_per_share": {
    "before": 24.9682587895715,
    "after": 28.38800565838983,
    "delta": 3.4197468688183292,
    "unit": "USD"
   }
  }
 }
}
```

→ tools/call get_valuation {}
← (4.1 ms, do;dur=0.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "enterprise_value=3088.8, equity_value=2838.8, value_per_share=28.3880, pv_explicit_fcf=708.5, pv_terminal_value=2380.3, terminal_value_share=0.7706, implied_exit_multiple=11.3761"
  }
 ],
 "structuredContent": {
  "kpis": {
   "enterprise_value": {
    "value": 3088.800565838983,
    "unit": "USD_m"
   },
   "equity_value": {
    "value": 2838.800565838983,
    "unit": "USD_m"
   },
   "value_per_share": {
    "value": 28.38800565838983,
    "unit": "USD"
   },
   "pv_explicit_fcf": {
    "value": 708.503316476749,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "value": 2380.2972493622337,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "value": 0.7706218639323822,
    "unit": "ratio"
   },
   "implied_exit_multiple": {
    "value": 11.376067132867133,
    "unit": "x"
   }
  },
  "inputs": {
   "ebit_margin": {
    "value": [
     0.19,
     0.2,
     0.21,
     0.22,
     0.22
    ],
    "unit": "ratio"
   },
   "revenue_growth": {
    "value": [
     0.11,
     0.09,
     0.07,
     0.05,
     0.04
    ],
    "unit": "ratio"
   },
   "tax_rate": {
    "value": 0.24,
    "unit": "ratio"
   },
   "terminal_growth": {
    "value": 0.02,
    "unit": "ratio"
   },
   "wacc": {
    "value": 0.0825,
    "unit": "ratio"
   }
  }
 }
}
```
saved expected state -> out/state-demo-1796931034.json

## Evict DO and restore from journal
stats before evict: {"wasmInitMs":0,"facadeLoadMs":4,"restored":false,"restoredDeltas":0,"calls":202,"startedAt":1796931038665,"build":{"stub":false,"pkg":"/home/user/.capy/work/m6/pkg","demo":"/workspace/chiselkit-sheet/facade/demo/dcf","at":"2026-12-10T19:30:34.533Z"},"coldStartMs":4,"journalRows":66}
evict: {"evicted":true,"error":"Error: evict requested"}

→ tools/call get_valuation {}
← (36.3 ms, do;dur=27.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "enterprise_value=3088.8, equity_value=2838.8, value_per_share=28.3880, pv_explicit_fcf=708.5, pv_terminal_value=2380.3, terminal_value_share=0.7706, implied_exit_multiple=11.3761"
  }
 ],
 "structuredContent": {
  "kpis": {
   "enterprise_value": {
    "value": 3088.800565838983,
    "unit": "USD_m"
   },
   "equity_value": {
    "value": 2838.800565838983,
    "unit": "USD_m"
   },
   "value_per_share": {
    "value": 28.38800565838983,
    "unit": "USD"
   },
   "pv_explicit_fcf": {
    "value": 708.503316476749,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "value": 2380.2972493622337,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "value": 0.7706218639323822,
    "unit": "ratio"
   },
   "implied_exit_multiple": {
    "value": 11.376067132867133,
    "unit": "x"
   }
  },
  "inputs": {
   "ebit_margin": {
    "value": [
     0.19,
     0.2,
     0.21,
     0.22,
     0.22
    ],
    "unit": "ratio"
   },
   "revenue_growth": {
    "value": [
     0.11,
     0.09,
     0.07,
     0.05,
     0.04
    ],
    "unit": "ratio"
   },
   "tax_rate": {
    "value": 0.24,
    "unit": "ratio"
   },
   "terminal_growth": {
    "value": 0.02,
    "unit": "ratio"
   },
   "wacc": {
    "value": 0.0825,
    "unit": "ratio"
   }
  }
 }
}
```
stats after evict: {"wasmInitMs":0,"facadeLoadMs":26,"restored":true,"restoredDeltas":66,"calls":1,"startedAt":1796931039910,"build":{"stub":false,"pkg":"/home/user/.capy/work/m6/pkg","demo":"/workspace/chiselkit-sheet/facade/demo/dcf","at":"2026-12-10T19:30:34.533Z"},"coldStartMs":26,"journalRows":66}
  PASS DO restored from 66 journal rows
  PASS get_valuation after evict+restore equals pre-evict state

RESULT: ALL PASS (workbook demo-1796931034)
