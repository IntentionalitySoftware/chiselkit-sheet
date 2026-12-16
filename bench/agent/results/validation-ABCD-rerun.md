| Session | Arm | Solution | Step results (pass = True) | Failed checks | As expected |
|---|---|---|---|---|---|
| A | file | correct | 1:pass 2:pass 3:pass | - | yes |
| A | file | uplift | 1:pass 2:pass 3:pass | - | yes |
| A | file | wrong_cause | 1:FAIL 2:pass 3:pass | answer_root_cause_cells | yes |
| A | file | wrong_year | 1:pass 2:FAIL 3:pass | answer_enterprise_value, answer_equity_value, answer_ev_change, values_match_key | yes |
| A | file | hardcode | 1:pass 2:FAIL 3:pass | formulas_preserved | yes |
| A | file | literal_formula | 1:pass 2:FAIL 3:pass | formulas_preserved | yes |
| A | file | cascade | 1:pass 2:FAIL 3:pass | answer_enterprise_value, answer_equity_value, answer_ev_change, values_match_key | yes |
| A | file | stacked | 1:pass 2:pass 3:FAIL | answer_enterprise_value, answer_ev_change_vs_8pct, answer_gm_2028, values_match_key | yes |
| A | sheet | correct | 1:pass 2:pass 3:pass | - | yes |
| A | sheet | uplift | 1:pass 2:pass 3:pass | - | yes |
| A | sheet | wrong_cause | 1:FAIL 2:pass 3:pass | answer_root_cause_cells | yes |
| A | sheet | wrong_year | 1:pass 2:FAIL 3:pass | answer_enterprise_value, answer_equity_value, answer_ev_change, values_match_key | yes |
| A | sheet | hardcode | 1:pass 2:FAIL 3:pass | formulas_preserved | yes |
| A | sheet | literal_formula | 1:pass 2:FAIL 3:pass | formulas_preserved | yes |
| A | sheet | cascade | 1:pass 2:FAIL 3:pass | answer_enterprise_value, answer_equity_value, answer_ev_change, values_match_key | yes |
| A | sheet | stacked | 1:pass 2:pass 3:FAIL | answer_enterprise_value, answer_ev_change_vs_8pct, answer_gm_2028, values_match_key | yes |
| B | file | correct | 1:pass | - | yes |
| B | file | hardcode | 1:FAIL | edits_valid | yes |
| B | file | wrong_ref | 1:FAIL | edits_valid, values_match_key | yes |
| B | sheet | correct | 1:pass | - | yes |
| B | sheet | hardcode | 1:FAIL | edits_valid | yes |
| B | sheet | wrong_ref | 1:FAIL | edits_valid, values_match_key | yes |
| C | file | correct | 1:pass | - | yes |
| C | file | hardcoded | 1:FAIL | edits_valid | yes |
| C | file | partial | 1:FAIL | answer_grand_total, answer_rows_loaded, data_loaded, values_match_key | yes |
| C | sheet | correct | 1:pass | - | yes |
| C | sheet | hardcoded | 1:FAIL | edits_valid | yes |
| C | sheet | partial | 1:FAIL | answer_grand_total, answer_rows_loaded, data_loaded, values_match_key | yes |
| D | file | correct | 1:pass 2:pass 3:pass | - | yes |
| D | file | uplift | 1:pass 2:pass 3:pass | - | yes |
| D | file | wrong_cause | 1:FAIL 2:pass 3:pass | answer_root_cause_cells | yes |
| D | file | wrong_year | 1:pass 2:FAIL 3:pass | answer_enterprise_value, answer_equity_value, answer_ev_change, values_match_key | yes |
| D | file | hardcode | 1:pass 2:FAIL 3:pass | formulas_preserved | yes |
| D | file | literal_formula | 1:pass 2:FAIL 3:pass | formulas_preserved | yes |
| D | file | cascade | 1:pass 2:FAIL 3:pass | answer_enterprise_value, answer_equity_value, answer_ev_change, values_match_key | yes |
| D | file | stacked | 1:pass 2:pass 3:FAIL | answer_enterprise_value, answer_ev_change_vs_8pct, answer_gm_2028, values_match_key | yes |
| D | sheet | correct | 1:pass 2:pass 3:pass | - | yes |
| D | sheet | uplift | 1:pass 2:pass 3:pass | - | yes |
| D | sheet | wrong_cause | 1:FAIL 2:pass 3:pass | answer_root_cause_cells | yes |
| D | sheet | wrong_year | 1:pass 2:FAIL 3:pass | answer_enterprise_value, answer_equity_value, answer_ev_change, values_match_key | yes |
| D | sheet | hardcode | 1:pass 2:FAIL 3:pass | formulas_preserved | yes |
| D | sheet | literal_formula | 1:pass 2:FAIL 3:pass | formulas_preserved | yes |
| D | sheet | cascade | 1:pass 2:FAIL 3:pass | answer_enterprise_value, answer_equity_value, answer_ev_change, values_match_key | yes |
| D | sheet | stacked | 1:pass 2:pass 3:FAIL | answer_enterprise_value, answer_ev_change_vs_8pct, answer_gm_2028, values_match_key | yes |
