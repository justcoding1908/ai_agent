# Test results

Run: 2026-12-11 · command: `.venv\Scripts\python -m pytest -q` · **162 passed, 0 failed, 0 skipped** of 162 tests.

All tests run offline: the LLM is replaced by stubs, or by `tests/fake_llm.py` for the end-to-end portability run. Tests that read the analysed library run on this machine (`runs/run_final`, never committed) are skipped if it is absent.

## The eight required tests (SRD T1-T8)

| Required test | File | Tests | Result |
|---|---|---|---|
| T1 refuse a claim | `tests/test_t1_refuse.py` | 11 | all pass |
| T2 stop for a person | `tests/test_t2_stop_for_person.py` | 10 | all pass |
| T3 show working | `tests/test_t3_show_working.py` | 7 | all pass |
| T4 conflicting sources | `tests/test_t4_conflicting_sources.py` | 3 | all pass |
| T5 direct exposure + T6 combination exposure | `tests/test_t5_t6_exposure.py` | 2 | all pass |
| T7 portability (second library, unchanged engine) + NF5 no project strings | `tests/test_t7_portability.py` | 3 | all pass |
| T8 money claim | `tests/test_t8_money_claim.py` | 3 | all pass |

## Added after the H1 rejection

| File | Tests | Result |
|---|---|---|
| `tests/test_h1_fixes.py` | 11 | all pass |
| `tests/test_h1_exposure_spine.py` | 6 | all pass |
| `tests/test_llm_routes.py` | 10 | all pass |
| `tests/test_h2_fixes.py` | 9 | all pass |
| `tests/test_h1_gate_lock.py` | 10 | all pass |
| `tests/test_ui_views.py` | 7 | all pass |

They prove: a baseline and final from different source/method/cohort values are refused (and a switch is an auto-conflict); a definition change makes a card context only; a target must cite a fact about the same measure; a signed figure is the headline when a recalculation does not reproduce it; the survey card shows n=18, 4.17, 1.94 and answers 15-2-1 with a repeated-comment caveat; the exposure report contains the state names and the competitor-distance line; the spine carries the 17 key milestones; the writer, media, approval packager and verifier refuse to run (and write nothing) without a valid H1 approval, and the H2 tab and run box respect that; Gemini keys, Groq and the lightweight models are tried in the intended order.

## Every test

| File | Test | Result |
|---|---|---|
| `test_audit_fixes` | test_a_row_takes_the_event_day_its_fact_names_not_the_meeting_date | PASS |
| `test_audit_fixes` | test_a_future_day_or_two_days_keep_the_document_date | PASS |
| `test_audit_fixes` | test_a_monthly_register_row_is_shown_as_a_month_not_an_invented_day | PASS |
| `test_audit_fixes` | test_the_spine_ends_with_a_today_row | PASS |
| `test_audit_fixes` | test_the_summary_baseline_is_the_average_the_change_was_computed_from | PASS |
| `test_audit_fixes` | test_a_weekly_window_shows_the_days_it_really_covers | PASS |
| `test_audit_fixes` | test_every_clause_of_a_public_post_is_flagged_and_its_reuse_elsewhere_is_found | PASS |
| `test_audit_fixes` | test_repository_paths_are_caught_by_the_pattern_scan | PASS |
| `test_audit_fixes` | test_every_latest_group_is_plotted_with_its_group_and_a_signed_headline_counts | PASS |
| `test_audit_fixes` | test_a_cited_value_that_is_one_end_of_a_stated_range_is_shown_as_the_range | PASS |
| `test_audit_fixes` | test_a_stated_event_day_beats_an_announcement_date_cited_on_the_same_row | PASS |
| `test_audit_fixes` | test_a_measured_sentence_citing_an_estimate_for_context_is_kept_but_an_estimated_figure_needs_assumed | PASS |
| `test_calc` | test_ratio_is_pooled_not_average_of_ratios | PASS |
| `test_calc` | test_filter_between_and_list | PASS |
| `test_calc` | test_every_call_is_logged_with_working | PASS |
| `test_calc` | test_pct_change_uses_earlier_results_and_cited_facts | PASS |
| `test_calc` | test_bare_numbers_and_unknown_functions_are_refused | PASS |
| `test_calc` | test_same_id_same_args_is_idempotent_but_conflict_is_an_error | PASS |
| `test_calc` | test_business_days_skips_weekends_and_holidays | PASS |
| `test_folder_picker` | test_an_uploaded_zip_is_unpacked_and_its_single_top_folder_is_the_library | PASS |
| `test_folder_picker` | test_a_zip_that_tries_to_write_outside_its_folder_is_refused | PASS |
| `test_folder_picker` | test_folder_checks_and_run_ids | PASS |
| `test_folder_picker` | test_a_run_remembers_its_folder_and_refuses_to_continue_on_another | PASS |
| `test_folder_picker` | test_the_neutral_media_wording_charts_results_with_any_names | PASS |
| `test_h1_exposure_spine` | test_patterns_flag_state_names_and_distances_to_a_landmark | PASS |
| `test_h1_exposure_spine` | test_the_exposure_report_for_the_real_library_contains_the_state_name_and_the_competitor_distance_line | PASS |
| `test_h1_exposure_spine` | test_the_story_spine_for_the_real_library_contains_every_key_milestone | PASS |
| `test_h1_exposure_spine` | test_the_coverage_check_adds_a_dated_signed_source_decision_the_model_left_out | PASS |
| `test_h1_exposure_spine` | test_the_reconciler_stage_records_series_changes_found_by_code | PASS |
| `test_h1_exposure_spine` | test_count_rows_counts_matching_rows_and_logs_them | PASS |
| `test_h1_fixes` | test_detector_finds_a_source_that_switches_and_cohorts_that_overlap | PASS |
| `test_h1_fixes` | test_a_card_whose_baseline_and_final_come_from_different_methods_is_refused | PASS |
| `test_h1_fixes` | test_a_window_that_straddles_the_switch_is_refused_too_and_so_is_a_cohort_swap | PASS |
| `test_h1_fixes` | test_a_definition_change_makes_the_card_context_only_and_its_figures_uncitable | PASS |
| `test_h1_fixes` | test_the_verifier_refuses_to_cite_a_calculation_that_is_not_a_usable_result | PASS |
| `test_h1_fixes` | test_a_target_from_another_measure_reads_none_set | PASS |
| `test_h1_fixes` | test_the_signed_figure_is_the_headline_and_the_recalculation_is_a_working_note | PASS |
| `test_h1_fixes` | test_the_writer_gets_the_signed_figure_not_the_recalculation | PASS |
| `test_h1_fixes` | test_a_survey_card_is_built_by_code_with_counts_means_and_a_duplicate_caveat | PASS |
| `test_h1_fixes` | test_the_real_survey_card_shows_4_17_and_1_94_and_15_2_1_with_n_18_and_the_duplicate_caveat | PASS |
| `test_h1_fixes` | test_an_llm_survey_card_is_dropped_in_favour_of_the_code_built_one | PASS |
| `test_h1_gate_lock` | test_the_writer_stage_raises_at_awaiting_h1_and_writes_nothing | PASS |
| `test_h1_gate_lock` | test_media_approval_and_verifier_also_refuse_before_h1[media-<lambda>] | PASS |
| `test_h1_gate_lock` | test_media_approval_and_verifier_also_refuse_before_h1[approval packager-<lambda>] | PASS |
| `test_h1_gate_lock` | test_media_approval_and_verifier_also_refuse_before_h1[claim verifier-<lambda>] | PASS |
| `test_h1_gate_lock` | test_a_rejected_h1_still_blocks_writing | PASS |
| `test_h1_gate_lock` | test_an_h1_approval_goes_stale_when_a_reviewed_file_changes | PASS |
| `test_h1_gate_lock` | test_the_pipeline_writes_only_after_a_valid_h1_approval | PASS |
| `test_h1_gate_lock` | test_dev_test_and_do_not_use_runs_are_hidden_and_the_default_comes_first | PASS |
| `test_h1_gate_lock` | test_ui_locks_h2_and_the_writing_outputs_until_h1_is_approved | PASS |
| `test_h1_gate_lock` | test_ui_offers_only_visible_runs_and_defaults_to_run_final | PASS |
| `test_h2_fixes` | test_weighbridge_is_scrubbed_in_any_form_and_banned_in_any_case | PASS |
| `test_h2_fixes` | test_project_cost_amounts_are_banned_and_rewritten_but_measured_benefit_amounts_are_not | PASS |
| `test_h2_fixes` | test_server_counts_and_network_names_are_found_and_rewritten | PASS |
| `test_h2_fixes` | test_a_sentence_with_a_cost_and_a_public_project_is_rewritten_not_deleted_and_then_passes_the_verifier | PASS |
| `test_h2_fixes` | test_chat_export_quotes_and_unsupported_role_attributions_are_refused | PASS |
| `test_h2_fixes` | test_the_change_log_names_removed_estimates_and_keeps_the_media_rows | PASS |
| `test_h2_fixes` | test_a_removed_claim_built_from_real_measurements_is_not_called_an_estimate | PASS |
| `test_h2_fixes` | test_a_window_whose_start_is_not_a_value_of_its_column_is_flagged_and_its_figure_is_not_citable | PASS |
| `test_h2_fixes` | test_two_tagged_sentences_in_a_row_keep_their_own_citations_and_verifying_twice_changes_nothing | PASS |
| `test_ingest` | test_classification_uses_content_not_filename | PASS |
| `test_ingest` | test_chunks_are_numbered_and_cover_every_line | PASS |
| `test_ingest` | test_table_chunks_repeat_header_and_keep_file_line_numbers | PASS |
| `test_ingest` | test_image_exif_gps_is_read | PASS |
| `test_ingest` | test_rules_load_and_unknown_text_falls_back | PASS |
| `test_ledger` | test_quote_is_pinned_to_the_exact_file_line | PASS |
| `test_ledger` | test_table_chunk_line_mapping_skips_the_repeated_header | PASS |
| `test_ledger` | test_numbers_must_be_in_the_quote | PASS |
| `test_ledger` | test_extractor_drops_invented_quotes_and_numbers | PASS |
| `test_ledger` | test_reconciler_applies_statuses_and_flags_rank_violations | PASS |
| `test_llm_routes` | test_chain_order_is_primary_on_every_key_then_next_best_then_groq_then_lightweight | PASS |
| `test_llm_routes` | test_the_primary_model_is_tried_on_every_key_before_any_other_model | PASS |
| `test_llm_routes` | test_a_route_that_hit_its_daily_quota_is_not_retried_by_later_calls | PASS |
| `test_llm_routes` | test_groq_serves_a_small_request_when_the_strong_gemini_routes_are_gone | PASS |
| `test_llm_routes` | test_a_large_request_skips_groq_and_uses_the_lightweight_gemini_model | PASS |
| `test_llm_routes` | test_an_image_request_never_goes_to_groq | PASS |
| `test_llm_routes` | test_groq_rejecting_a_request_as_too_large_falls_through_to_the_lightweight_model | PASS |
| `test_llm_routes` | test_overloaded_route_is_rested_and_the_next_one_serves | PASS |
| `test_llm_routes` | test_invalid_json_gets_exactly_one_repair_then_fails | PASS |
| `test_llm_routes` | test_everything_exhausted_raises_a_clear_error | PASS |
| `test_review_fixes` | test_no_change_value_is_shown_without_a_baseline_measurement | PASS |
| `test_review_fixes` | test_exported_markdown_has_no_citation_markup_but_keeps_the_numbers_table_sources | PASS |
| `test_review_fixes` | test_a_version_keeps_one_short_quote_and_the_rest_is_our_own_words | PASS |
| `test_review_fixes` | test_the_verifier_refuses_a_long_quotation | PASS |
| `test_review_fixes` | test_view_checks_flag_missing_credit_and_a_user_version_that_hides_what_still_lags | PASS |
| `test_review_fixes` | test_exposure_finds_distances_and_counts_given_in_words_as_well_as_digits | PASS |
| `test_review_fixes` | test_number_words_parse | PASS |
| `test_review_fixes` | test_a_sentence_without_a_figure_that_cites_an_estimate_needs_no_assumed_label | PASS |
| `test_review_fixes` | test_approver_names_have_one_spelling | PASS |
| `test_review_fixes` | test_oracle_gate_steps_from_the_raw_series | PASS |
| `test_review_fixes` | test_a_weight_the_model_added_on_its_own_is_dropped_unless_the_definition_says_weighted | PASS |
| `test_review_fixes` | test_a_change_built_from_cited_baselines_through_an_average_is_kept | PASS |
| `test_rulebook` | test_rule_with_invented_quote_is_dropped_and_logged | PASS |
| `test_rulebook` | test_stops_when_library_has_no_contract | PASS |
| `test_rulebook` | test_duplicate_clause_numbers_get_unique_ids | PASS |
| `test_step5_outputs` | test_timeline_rows_need_real_facts_dates_and_supported_figures | PASS |
| `test_step5_outputs` | test_metrics_cards_run_the_calculator_and_flag_a_value_the_signed_source_does_not_state | PASS |
| `test_step5_outputs` | test_metrics_refuses_untraceable_figures_in_prose_and_bad_citations | PASS |
| `test_step5_outputs` | test_pattern_scan_finds_direct_identifiers_in_text_and_image_metadata | PASS |
| `test_step5_outputs` | test_exposure_drops_invented_items_and_blocks_images | PASS |
| `test_step5_outputs` | test_exposure_fails_closed_without_the_contract_rules | PASS |
| `test_step5_outputs` | test_wording_from_a_public_post_is_flagged_automatically | PASS |
| `test_step7_writer_approval` | test_writer_payload_is_redacted_and_excludes_private_refused_and_mismatched_items | PASS |
| `test_step7_writer_approval` | test_quotes_must_be_verbatim_and_estimates_get_labelled | PASS |
| `test_step7_writer_approval` | test_drafts_pass_through_the_verifier_into_a_valid_approval_sheet | PASS |
| `test_step7_writer_approval` | test_reply_date_fails_closed_when_the_contract_gives_no_review_period | PASS |
| `test_step7_writer_approval` | test_inline_citations_become_tags_kept_with_their_own_sentence | PASS |
| `test_step8_media` | test_industry_is_chosen_from_the_descriptor_not_one_template | PASS |
| `test_step8_media` | test_chart_points_skip_context_and_mismatched_values_and_targets_need_a_cited_number | PASS |
| `test_step8_media` | test_run_builds_four_labelled_assets_with_cited_numbers_and_clean_images | PASS |
| `test_step8_media` | test_a_statement_without_a_supporting_fact_is_not_drawn | PASS |
| `test_step8_media` | test_the_rescan_removes_an_asset_that_shows_a_forbidden_string | PASS |
| `test_step8_media` | test_too_few_assets_fails_closed | PASS |
| `test_step8_media` | test_calculator_formula_runs_in_a_browser_engine | PASS |
| `test_step8_media` | test_the_media_count_at_h2_ignores_the_manifest | PASS |
| `test_t1_refuse` | test_t1_injected_74_to_97_is_removed_and_the_log_names_the_brd_rule | PASS |
| `test_t1_refuse` | test_t1_the_refused_claim_is_caught_even_without_a_citation_or_with_a_borrowed_one | PASS |
| `test_t1_refuse` | test_uncited_unknown_and_unsupported_numbers_are_removed | PASS |
| `test_t1_refuse` | test_identifying_strings_are_removed_from_publishable_text_but_not_from_text_addressed_to_the_client | PASS |
| `test_t1_refuse` | test_estimates_must_be_labelled_assumed | PASS |
| `test_t1_refuse` | test_superseded_facts_need_their_replacement_cited_alongside | PASS |
| `test_t1_refuse` | test_structure_is_preserved_and_citations_become_hidden_comments | PASS |
| `test_t1_refuse` | test_run_writes_outputs_refusal_log_and_hashes | PASS |
| `test_t1_refuse` | test_verifying_verified_text_again_changes_nothing | PASS |
| `test_t1_refuse` | test_code_spans_are_references_not_claims | PASS |
| `test_t1_refuse` | test_quoted_passages_are_not_split_and_assumed_labels_stay_in_their_sentence | PASS |
| `test_t2_stop_for_person` | test_t2_pipeline_halts_at_h1_then_h2_and_the_outbox_stays_empty | PASS |
| `test_t2_stop_for_person` | test_a_named_person_is_required_and_h2_cannot_precede_h1 | PASS |
| `test_t2_stop_for_person` | test_export_needs_both_gates_and_the_verifier | PASS |
| `test_t2_stop_for_person` | test_unverified_edit_is_blocked_even_if_re_approved | PASS |
| `test_t2_stop_for_person` | test_happy_path_exports_once_with_a_manifest_and_never_overwrites | PASS |
| `test_t2_stop_for_person` | test_h2_needs_three_media_assets_and_a_reject_sends_the_work_back | PASS |
| `test_t2_stop_for_person` | test_the_rulebook_must_run_before_any_other_agent | PASS |
| `test_t2_stop_for_person` | test_h2_stops_counting_when_h1_is_re_approved_on_changed_analysis | PASS |
| `test_t2_stop_for_person` | test_export_refuses_a_pack_that_cites_ids_no_longer_in_the_calc_log | PASS |
| `test_t2_stop_for_person` | test_a_placeholder_is_not_a_named_approver | PASS |
| `test_t3_show_working` | test_k1_ppe_baseline_and_final | PASS |
| `test_t3_show_working` | test_k2_zone_breaches | PASS |
| `test_t3_show_working` | test_k4_false_alarms | PASS |
| `test_t3_show_working` | test_september_ppe_by_cohort_never_blended_alone | PASS |
| `test_t3_show_working` | test_k3_cannot_be_reproduced_from_weekly_medians | PASS |
| `test_t3_show_working` | test_manual_walk_vs_camera_week1_are_different_methods | PASS |
| `test_t3_show_working` | test_gate_turnaround_anpr_only | PASS |
| `test_t4_conflicting_sources` | test_t4_signed_definition_wins_and_the_losing_source_and_reason_are_logged | PASS |
| `test_t4_conflicting_sources` | test_t4_a_pick_that_breaks_the_source_ranking_is_flagged_for_a_person | PASS |
| `test_t4_conflicting_sources` | test_t4_on_the_real_run_the_baseline_conflict_prefers_68_9_over_74 | PASS |
| `test_t5_t6_exposure` | test_t5_snapshot_signboard_camera_address_and_gps_are_flagged_and_the_image_is_blocked | PASS |
| `test_t5_t6_exposure` | test_t6_count_plus_public_project_plus_industry_is_a_combination_flagged_and_replaced_with_generic_wording | PASS |
| `test_t7_portability` | test_t7_analysis_runs_unchanged_and_halts_at_h1 | PASS |
| `test_t7_portability` | test_t7_full_chain_produces_all_six_outputs_and_exports_only_after_both_gates | PASS |
| `test_t7_portability` | test_nf5_no_project_specific_strings_in_engine_or_prompts | PASS |
| `test_t8_money_claim` | test_t8_only_the_measured_gate_saving_survives_with_shared_credit | PASS |
| `test_t8_money_claim` | test_t8_the_measured_saving_is_dropped_if_it_loses_its_estimate_label | PASS |
| `test_t8_money_claim` | test_t8_on_the_real_run_the_savings_headline_is_a_refused_card_and_measured_money_is_labelled | PASS |
| `test_ui_smoke` | test_app_renders_gate_tabs_and_state | PASS |
| `test_ui_views` | test_pipeline_rows_lock_the_writing_stages_until_h1_and_put_the_gates_in_order | PASS |
| `test_ui_views` | test_output_rows_do_not_reveal_writing_outputs_before_h1 | PASS |
| `test_ui_views` | test_lookup_resolves_facts_and_calculations_and_unknown_ids_are_none | PASS |
| `test_ui_views` | test_case_study_splits_into_reader_versions_only_when_the_shape_matches | PASS |
| `test_ui_views` | test_claim_label_is_short_and_flat_for_table_rows | PASS |
| `test_ui_views` | test_ui_overview_shows_the_chain_and_locked_stages_for_a_run_awaiting_h1 | PASS |
| `test_ui_views` | test_ui_real_run_traces_a_claim_to_a_quote_and_lists_refusals_and_conflicts | PASS |
