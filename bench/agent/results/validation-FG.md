| Session | Arm | Solution | Step results (pass = True) | Failed checks | As expected |
|---|---|---|---|---|---|
| G | file | correct | 1:pass 2:pass 3:pass | - | yes |
| G | file | adjust | 1:pass 2:pass 3:pass | - | yes |
| G | file | wrong_cause | 1:FAIL 2:pass 3:pass | answer_root_cause_cells | yes |
| G | file | wrong_lanes | 1:FAIL 2:pass 3:pass | answer_top_lanes | yes |
| G | file | wrong_cut | 1:pass 2:FAIL 3:FAIL | answer_fy_cost, answer_fy_cost_change, answer_fy_cost_change_vs_25pct, answer_sept_cost_per_tonne, values_match_key | yes |
| G | file | wrong_month | 1:pass 2:FAIL 3:FAIL | answer_fy_cost, answer_fy_cost_change, answer_fy_cost_change_vs_25pct, answer_sept_cost_per_tonne, values_match_key | yes |
| G | file | hardcode | 1:pass 2:FAIL 3:pass | formulas_preserved | yes |
| G | file | stacked | 1:pass 2:pass 3:FAIL | answer_fy_cost, answer_fy_cost_change_vs_25pct, answer_sept_cost_per_tonne, values_match_key | yes |
| G | sheet | correct | 1:pass 2:pass 3:pass | - | yes |
| G | sheet | adjust | 1:pass 2:pass 3:pass | - | yes |
| G | sheet | wrong_cause | 1:FAIL 2:pass 3:pass | answer_root_cause_cells | yes |
| G | sheet | wrong_lanes | 1:FAIL 2:pass 3:pass | answer_top_lanes | yes |
| G | sheet | wrong_cut | 1:pass 2:FAIL 3:FAIL | answer_fy_cost, answer_fy_cost_change, answer_fy_cost_change_vs_25pct, answer_sept_cost_per_tonne, values_match_key | yes |
| G | sheet | wrong_month | 1:pass 2:FAIL 3:FAIL | answer_fy_cost, answer_fy_cost_change, answer_fy_cost_change_vs_25pct, answer_sept_cost_per_tonne, values_match_key | yes |
| G | sheet | hardcode | 1:pass 2:FAIL 3:pass | formulas_preserved | yes |
| G | sheet | stacked | 1:pass 2:pass 3:FAIL | answer_fy_cost, answer_fy_cost_change_vs_25pct, answer_sept_cost_per_tonne, values_match_key | yes |
| F | file | correct | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:pass 23:pass 24:pass 25:pass | - | yes |
| F | file | replay | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:pass 23:pass 24:pass 25:pass | - | yes |
| F | file | slip | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:FAIL 21:pass 22:FAIL 23:pass 24:FAIL 25:pass | answer_changed_inputs, answer_changed_list, answer_enterprise_value, answer_equity_per_share, answer_equity_value | yes |
| F | file | wrong_state | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:FAIL 22:pass 23:pass 24:pass 25:pass | answer_equity_per_share | yes |
| F | file | stale_value | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:FAIL 23:pass 24:pass 25:pass | answer_changed_list | yes |
| F | file | missing_line | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:FAIL 23:pass 24:pass 25:pass | answer_changed_inputs, answer_changed_list | yes |
| F | file | wrong_step | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:pass 23:FAIL 24:pass 25:pass | answer_ev_change, answer_step | yes |
| F | file | wrong_without | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:pass 23:pass 24:FAIL 25:pass | answer_enterprise_value, answer_equity_per_share, answer_equity_value | yes |
| F | file | wrong_restore | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:pass 23:pass 24:pass 25:FAIL | answer_enterprise_value, answer_equity_per_share, answer_equity_value, values_match_key | yes |
| F | file | no_restore | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:pass 23:pass 24:pass 25:FAIL | answer_enterprise_value, answer_equity_per_share, answer_equity_value, values_match_key | yes |
| F | file | hardcode | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:pass 23:pass 24:pass 25:FAIL | formulas_preserved | yes |
| F | sheet | correct | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:pass 23:pass 24:pass 25:pass | - | yes |
| F | sheet | replay | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:pass 23:pass 24:pass 25:pass | - | yes |
| F | sheet | slip | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:FAIL 21:pass 22:FAIL 23:pass 24:FAIL 25:pass | answer_changed_inputs, answer_changed_list, answer_enterprise_value, answer_equity_per_share, answer_equity_value | yes |
| F | sheet | wrong_state | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:FAIL 22:pass 23:pass 24:pass 25:pass | answer_equity_per_share | yes |
| F | sheet | stale_value | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:FAIL 23:pass 24:pass 25:pass | answer_changed_list | yes |
| F | sheet | missing_line | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:FAIL 23:pass 24:pass 25:pass | answer_changed_inputs, answer_changed_list | yes |
| F | sheet | wrong_step | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:pass 23:FAIL 24:pass 25:pass | answer_ev_change, answer_step | yes |
| F | sheet | wrong_without | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:pass 23:pass 24:FAIL 25:pass | answer_enterprise_value, answer_equity_per_share, answer_equity_value | yes |
| F | sheet | wrong_restore | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:pass 23:pass 24:pass 25:FAIL | answer_enterprise_value, answer_equity_per_share, answer_equity_value, values_match_key | yes |
| F | sheet | no_restore | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:pass 23:pass 24:pass 25:FAIL | answer_enterprise_value, answer_equity_per_share, answer_equity_value, values_match_key | yes |
| F | sheet | hardcode | 1:pass 2:pass 3:pass 4:pass 5:pass 6:pass 7:pass 8:pass 9:pass 10:pass 11:pass 12:pass 13:pass 14:pass 15:pass 16:pass 17:pass 18:pass 19:pass 20:pass 21:pass 22:pass 23:pass 24:pass 25:FAIL | formulas_preserved, values_match_key | yes |
