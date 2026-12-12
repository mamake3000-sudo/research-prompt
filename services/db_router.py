"""3層スコープ自動ルーティング・オントロジー/隣接カテゴリー連想拡張・視点別ソート・差分検知."""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

import pandas as pd

from config import (
    ALL_REAL_NOTEBOOKS,
    LIMITS,
    PERSONA_BOOST_KEYWORDS,
    normalize_notebook_name,
    now_jst,
    parse_csv_tokens,
    safe_int,
    to_bool,
)


def _parse_date_safe(val: Any) -> Optional[datetime]:
    s = str(val or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d", "%Y-%m"):
        try:
            return datetime.strptime(
                s[
                    : len(
                        fmt.replace("%Y", "2026")
                        .replace("%m", "01")
                        .replace("%d", "01")
                        .replace("%H", "00")
                        .replace("%M", "00")
                        .replace("%S", "00")
                    )
                ],
                fmt,
            )
        except ValueError:
            continue
    m = re.match(r"^(\d{4})[-/](\d{1,2})(?:[-/](\d{1,2}))?", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
        try:
            return datetime(y, mo, d)
        except ValueError:
            return None
    return None


def _relative_freshness_bonus(pub_date_str: str, ref_dt: datetime) -> int:
    """JST基準の相対鮮度ボーナス（v1.0.1是正継承）."""
    dt = _parse_date_safe(pub_date_str)
    if not dt:
        return 0
    days = max(0, (ref_dt.replace(tzinfo=None) - dt).days)
    if days <= 14:
        return 14
    if days <= 45:
        return 10
    if days <= 120:
        return 6
    if days <= 365:
        return 2
    return 0


def get_macro_db_ids(registry_df: pd.DataFrame) -> Set[str]:
    """00_DB_Registry の db_type == 'MACRO_STAT' から動的にマクロ統計DB識別子を取得する."""
    out: Set[str] = set()
    if registry_df is not None and not registry_df.empty and "db_type" in registry_df.columns:
        mask = registry_df["db_type"].astype(str).str.strip().str.upper() == "MACRO_STAT"
        for db_id in registry_df.loc[mask, "db_id"].tolist():
            s = str(db_id or "").strip()
            if s:
                out.add(s)
    if not out:
        out.add("DB_MACRO_STAT")
    return out


def compute_persona_display_score(
    row: Dict[str, Any], persona: str, active_region_tokens: Optional[List[str]] = None
) -> int:
    """視点切替時の非破壊表示ソートスコアを算出する（シート値は改変しない・最大+10点ブースト）."""
    base = safe_int(row.get("total_score_100"), default=0)
    if base <= 0:
        # 旧v1.x行（priority_score 1..5 のみ）への後方互換換算
        star = safe_int(row.get("priority_score"), default=3)
        base = min(100, star * 18)

    p = str(persona or "HYBRID").upper()
    hay = " ".join(
        str(row.get(k, "") or "")
        for k in ("title", "summary", "category_l1", "category_l2", "region_scope", "origin_type", "alert_subtype")
    )
    boost = 0

    row_persona = str(row.get("persona", "BOTH")).upper()
    if p != "HYBRID" and row_persona == p:
        boost += 5

    for kw in PERSONA_BOOST_KEYWORDS.get(p, []):
        if kw in hay:
            boost += 5
            break

    if p == "HYBRID" and to_bool(row.get("is_gap_alert", False)):
        boost += 5

    if active_region_tokens and p in ("BANK_MANAGER", "HYBRID"):
        if any(rt in hay for rt in active_region_tokens if len(rt) >= 2):
            boost += 5

    return base + min(10, boost)


def parse_region_scope_to_3tier(region_scope: str, regions_df: pd.DataFrame) -> Tuple[str, str, str]:
    """'中部/静岡県/西部' や '浜松' 等のタグから3階層（地方・都道府県・地区）を安全復元する（A-1具体地区優先）."""
    raw = str(region_scope or "").strip()
    if not raw or raw == "全国" or regions_df is None or regions_df.empty:
        return ("全国", "全国", "全国")

    parts = [p.strip() for p in re.split(r"[/／,、\s]+", raw) if p.strip()]
    active_df = regions_df[regions_df["is_active"].apply(to_bool)] if "is_active" in regions_df.columns else regions_df

    if len(parts) >= 3:
        sub = active_df[
            (active_df["region_l1_area"].astype(str) == parts[0])
            & (active_df["region_l2_pref"].astype(str) == parts[1])
            & (active_df["region_l3_district"].astype(str).str.contains(re.escape(parts[2]), na=False))
        ]
        if not sub.empty:
            r = sub.iloc[0]
            return (str(r["region_l1_area"]), str(r["region_l2_pref"]), str(r["region_l3_district"]))

    # A-1: 都市名検索では「地方全体」「全県」より具体的な県内地区行を優先マッチさせる
    specific_dist_df = active_df[
        ~active_df["region_l3_district"].astype(str).isin(["全国", "地方全体", "全県"])
    ]
    pref_level_df = active_df[
        ~active_df["region_l2_pref"].astype(str).isin(["全国", "地方全体"])
    ]

    for token in reversed(parts):
        if len(token) < 2:
            continue
        sub_dist = specific_dist_df[
            specific_dist_df["region_l3_district"].astype(str).str.contains(re.escape(token), na=False)
        ]
        if not sub_dist.empty:
            r = sub_dist.iloc[0]
            return (str(r["region_l1_area"]), str(r["region_l2_pref"]), str(r["region_l3_district"]))
        sub_pref = pref_level_df[
            pref_level_df["region_l2_pref"].astype(str).str.contains(re.escape(token), na=False)
        ]
        if not sub_pref.empty:
            r = sub_pref.iloc[0]
            return (str(r["region_l1_area"]), str(r["region_l2_pref"]), str(r["region_l3_district"]))
        # 1) 具体的な県内地区の major_cities を最優先
        sub_city_spec = specific_dist_df[
            specific_dist_df["major_cities"].astype(str).str.contains(re.escape(token), na=False)
        ]
        if not sub_city_spec.empty:
            r = sub_city_spec.iloc[0]
            return (str(r["region_l1_area"]), str(r["region_l2_pref"]), str(r["region_l3_district"]))
        # 2) 都道府県全県行
        sub_city_pref = pref_level_df[
            pref_level_df["major_cities"].astype(str).str.contains(re.escape(token), na=False)
        ]
        if not sub_city_pref.empty:
            r = sub_city_pref.iloc[0]
            return (str(r["region_l1_area"]), str(r["region_l2_pref"]), str(r["region_l3_district"]))
        # 3) 広域地方全体行（フォールバック）
        sub_city = active_df[active_df["major_cities"].astype(str).str.contains(re.escape(token), na=False)]
        if not sub_city.empty:
            r = sub_city.iloc[0]
            return (str(r["region_l1_area"]), str(r["region_l2_pref"]), str(r["region_l3_district"]))

    return ("全国", "全国", "全国")


def lookup_region_meta(region_path: str, regions_df: Optional[pd.DataFrame]) -> Optional[Dict[str, Any]]:
    """region_path 文字列から 06_Region_Master の該当レコード辞書を復元する（S-5定点差分用）."""
    if not region_path or str(region_path).strip() in ("", "全国") or regions_df is None or regions_df.empty:
        return None
    l1, l2, l3 = parse_region_scope_to_3tier(region_path, regions_df)
    if l2 in ("", "全国"):
        return None
    active_df = regions_df[regions_df["is_active"].apply(to_bool)] if "is_active" in regions_df.columns else regions_df
    sub = active_df[
        (active_df["region_l1_area"].astype(str) == l1)
        & (active_df["region_l2_pref"].astype(str) == l2)
        & (active_df["region_l3_district"].astype(str) == l3)
    ]
    if not sub.empty:
        return sub.iloc[0].to_dict()
    return None


def extract_region_tokens(region_meta: Optional[Dict[str, Any]]) -> List[str]:
    """region_meta 辞書からブースト・検索用の地域トークン一覧を抽出する."""
    if not region_meta:
        return []
    tokens: List[str] = []
    for k in ("region_l2_pref", "region_l3_district", "major_cities", "key_industries", "regional_stat_keywords"):
        tokens.extend(parse_csv_tokens(region_meta.get(k)))
    return [t for t in tokens if t not in ("全国", "地方全体", "全県") and len(t) >= 2]


def _extract_tokens(text: str) -> List[str]:
    toks = re.split(r"[\s　、。・,\/()（）\[\]｜|]+", str(text or "").lower())
    seen: Set[str] = set()
    out: List[str] = []
    for t in toks:
        t = t.strip()
        if len(t) >= 2 and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def collect_notebook_candidates(
    selected_cat_row: Optional[Dict[str, Any]],
    basket_signals: List[Dict[str, Any]],
    categories_df: Optional[pd.DataFrame],
    snapshot_df: Optional[pd.DataFrame],
) -> Dict[str, List[str]]:
    """キャップなしで推奨Notebook（コア＋バスケット関連）と隣接カテゴリーNotebook・全24冊候補を収集する."""
    recommended: List[str] = []
    cross_nbs: List[str] = []
    cross_cat_ids: Set[str] = set()

    def _add_unique(target: List[str], raw_nb: str) -> None:
        norm = normalize_notebook_name(raw_nb)
        if norm and norm not in target:
            target.append(norm)

    # 1. 選択カテゴリーの優先Notebook（キャップなし）
    if selected_cat_row:
        for nb in parse_csv_tokens(selected_cat_row.get("priority_notebooks")):
            _add_unique(recommended, nb)
        cross_cat_ids.update(parse_csv_tokens(selected_cat_row.get("cross_category_ids")))

    # 2. バスケット選択シグナル群のカテゴリー＆紐づき資料に由来するNotebook（複数掛け合わせ対応）
    basket_cat_l2s: Set[str] = set()
    basket_doc_ids: Set[str] = set()
    for sig in basket_signals or []:
        c2 = str(sig.get("category_l2", "")).strip()
        if c2:
            basket_cat_l2s.add(c2)
        basket_doc_ids.update(parse_csv_tokens(sig.get("matched_doc_ids")))

    if categories_df is not None and not categories_df.empty and basket_cat_l2s:
        sub_sig_cats = categories_df[categories_df["category_l2"].astype(str).isin(basket_cat_l2s)]
        for _, crow in sub_sig_cats.iterrows():
            for nb in parse_csv_tokens(crow.get("priority_notebooks")):
                _add_unique(recommended, nb)
            cross_cat_ids.update(parse_csv_tokens(crow.get("cross_category_ids")))

    if snapshot_df is not None and not snapshot_df.empty and basket_doc_ids:
        sub_docs = snapshot_df[snapshot_df["snapshot_id"].astype(str).isin(basket_doc_ids)]
        for _, drow in sub_docs.iterrows():
            nb_val = normalize_notebook_name(str(drow.get("notebook_name", "")))
            if nb_val in ALL_REAL_NOTEBOOKS:
                _add_unique(recommended, nb_val)

    # 3. 隣接カテゴリー（cross_category_ids）の推奨Notebook（ワンクリック追加候補）
    if categories_df is not None and not categories_df.empty and cross_cat_ids:
        sub_cross = categories_df[categories_df["cat_id"].astype(str).isin(cross_cat_ids)]
        for _, crow in sub_cross.iterrows():
            for nb in parse_csv_tokens(crow.get("priority_notebooks")):
                norm = normalize_notebook_name(nb)
                if norm and norm not in recommended and norm not in cross_nbs:
                    cross_nbs.append(norm)

    # 4. 全24冊＋マスタ/推奨に存在する正規化済みNotebook一覧（選択肢用）
    all_options: List[str] = list(ALL_REAL_NOTEBOOKS)
    for nb in recommended + cross_nbs:
        if nb and nb not in all_options:
            all_options.append(nb)

    return {
        "recommended_notebooks": recommended,
        "cross_notebooks": cross_nbs,
        "all_notebooks": all_options,
    }


def route_three_layer_sources(
    snapshot_df: pd.DataFrame,
    categories_df: pd.DataFrame,
    registry_df: pd.DataFrame,
    selected_cat_row: Optional[Dict[str, Any]],
    basket_signals: List[Dict[str, Any]],
    region_meta: Optional[Dict[str, Any]] = None,
    free_text: str = "",
    ref_dt: Optional[datetime] = None,
    override_priority_notebooks: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """basic_design_v2.0.1.md Section 5.1 ＋ v2.0.2 Notebookキャップ解除準拠の3層スコープ自動ルーティング."""
    ref_time = ref_dt or now_jst()
    macro_db_ids = get_macro_db_ids(registry_df)

    # 1. 参照Notebook（キャップなし・UI自由選択の上書きに対応）
    nb_bundle = collect_notebook_candidates(
        selected_cat_row=selected_cat_row,
        basket_signals=basket_signals,
        categories_df=categories_df,
        snapshot_df=snapshot_df,
    )
    if override_priority_notebooks is not None:
        priority_notebooks: List[str] = []
        for nb in override_priority_notebooks:
            norm_nb = normalize_notebook_name(nb)
            if norm_nb and norm_nb not in priority_notebooks:
                priority_notebooks.append(norm_nb)
    else:
        priority_notebooks = list(nb_bundle["recommended_notebooks"])

    # 2. コア優先DB・Series_ID・キーワードの集約
    priority_dbs: Set[str] = set()
    priority_macro_codes: Set[str] = set()
    core_keywords: List[str] = []
    cross_cat_ids: Set[str] = set()
    counter_keywords: List[str] = []
    basket_doc_ids: Set[str] = set()
    counterpart_series_set: List[str] = []
    pitfall_notes: List[str] = []

    if selected_cat_row:
        priority_dbs.update(parse_csv_tokens(selected_cat_row.get("priority_db_ids")))
        priority_macro_codes.update(c.upper() for c in parse_csv_tokens(selected_cat_row.get("priority_macro_codes")))
        core_keywords.extend(parse_csv_tokens(selected_cat_row.get("routing_keywords")))
        cross_cat_ids.update(parse_csv_tokens(selected_cat_row.get("cross_category_ids")))
        counter_keywords.extend(parse_csv_tokens(selected_cat_row.get("counter_check_keywords")))

    for sig in basket_signals or []:
        basket_doc_ids.update(parse_csv_tokens(sig.get("matched_doc_ids")))
        for mc in parse_csv_tokens(sig.get("matched_macro_codes")):
            priority_macro_codes.add(mc.upper())
        for cp in parse_csv_tokens(sig.get("counterpart_series_ids")):
            if cp.upper() not in counterpart_series_set:
                counterpart_series_set.append(cp.upper())
        pf = str(sig.get("interpretation_pitfalls", "") or "").strip()
        if pf and pf not in pitfall_notes:
            pitfall_notes.append(pf)
        core_keywords.extend(_extract_tokens(str(sig.get("title", "")) + " " + str(sig.get("category_l2", ""))))

    region_tokens = extract_region_tokens(region_meta)
    free_tokens = _extract_tokens(free_text)
    core_kw_lower = [k.lower() for k in (core_keywords + free_tokens) if len(k) >= 2]

    # 3. 隣接カテゴリー（cross_category_ids）から Layer 2 広域連想語・DBを収集
    cross_dbs: Set[str] = set()
    cross_kw_lower: List[str] = []
    cross_macro_codes: Set[str] = set()
    if categories_df is not None and not categories_df.empty and cross_cat_ids:
        sub_cross = categories_df[categories_df["cat_id"].astype(str).isin(cross_cat_ids)]
        for _, crow in sub_cross.iterrows():
            cross_dbs.update(parse_csv_tokens(crow.get("priority_db_ids")))
            cross_kw_lower.extend(k.lower() for k in parse_csv_tokens(crow.get("routing_keywords")) if len(k) >= 2)
            cross_macro_codes.update(c.upper() for c in parse_csv_tokens(crow.get("priority_macro_codes")))

    counter_kw_lower = [k.lower() for k in counter_keywords if len(k) >= 2]
    priority_nb_set = set(priority_notebooks)

    if snapshot_df is None or snapshot_df.empty:
        return {
            "priority_notebooks": priority_notebooks,
            "cross_notebooks": nb_bundle["cross_notebooks"],
            "all_notebooks": nb_bundle["all_notebooks"],
            "layer1_core": [],
            "layer2_cross": [],
            "layer3_counter": [],
            "macro_series": [],
            "counterpart_series_ids": counterpart_series_set,
            "pitfall_notes": pitfall_notes,
        }

    # 4. 全スナップショット行をスコアリングし、文書系 vs マクロ統計系へ分離
    doc_candidates: List[Dict[str, Any]] = []
    macro_candidates: List[Dict[str, Any]] = []

    for _, srow in snapshot_df.iterrows():
        rec = srow.to_dict()
        sid = str(rec.get("snapshot_id", "")).strip()
        db_id = str(rec.get("db_id", "")).strip()
        if not sid or not db_id:
            continue

        doc_code = str(rec.get("doc_or_series_id", "")).strip()
        doc_code_upper = doc_code.upper()
        norm_nb = normalize_notebook_name(str(rec.get("notebook_name", "")))
        rec["notebook_name_resolved"] = norm_nb

        hay = " ".join(
            str(rec.get(k, "") or "")
            for k in ("title", "category_tags", "region_tags", "source_sheet", "key_metrics_note", "counterpart_refs")
        ).lower()
        fresh = _relative_freshness_bonus(str(rec.get("published_date", "")), ref_time)

        core_sc = fresh
        if sid in basket_doc_ids:
            core_sc += 45
        if doc_code_upper and doc_code_upper in priority_macro_codes:
            core_sc += 40
        if db_id in priority_dbs:
            core_sc += 12
        if norm_nb and norm_nb in priority_nb_set:
            core_sc += 18
        if to_bool(rec.get("is_pinned_core", False)):
            core_sc += 8

        kw_hits = sum(1 for kw in core_kw_lower[:25] if kw in hay)
        core_sc += min(30, kw_hits * 5)

        reg_hits = sum(1 for rt in region_tokens[:15] if rt.lower() in hay)
        core_sc += min(20, reg_hits * 6)

        cross_sc = fresh
        if db_id in cross_dbs and db_id not in priority_dbs:
            cross_sc += 14
        if norm_nb and norm_nb in priority_nb_set:
            cross_sc += 8
        cross_hits = sum(1 for kw in cross_kw_lower[:30] if kw in hay)
        cross_sc += min(30, cross_hits * 4)
        if doc_code_upper and doc_code_upper in cross_macro_codes:
            cross_sc += 28
        if str(rec.get("counterpart_refs", "")).strip():
            cross_sc += 6

        counter_sc = fresh // 2
        if doc_code_upper and doc_code_upper in counterpart_series_set:
            counter_sc += 45
        counter_hits = sum(1 for kw in counter_kw_lower[:20] if kw in hay)
        counter_sc += min(30, counter_hits * 7)
        if "衝突" in str(rec.get("pitfall_or_anchor_note", "")) or "Veto" in str(rec.get("key_metrics_note", "")):
            counter_sc += 18

        rec["_core_score"] = core_sc
        rec["_cross_score"] = cross_sc
        rec["_counter_score"] = counter_sc

        if db_id in macro_db_ids:
            if doc_code_upper in priority_macro_codes:
                for cp in parse_csv_tokens(rec.get("counterpart_refs")):
                    if cp.upper() not in counterpart_series_set:
                        counterpart_series_set.append(cp.upper())
                pa = str(rec.get("pitfall_or_anchor_note", "")).strip()
                if pa and pa not in pitfall_notes:
                    pitfall_notes.append(f"[{doc_code}] {pa}")
            macro_candidates.append(rec)
        else:
            doc_candidates.append(rec)

    # 5. Layer 1 / Layer 2 / Layer 3 へ重複なく役割振分
    used_sids: Set[str] = set()

    doc_candidates.sort(key=lambda x: (x["_core_score"], str(x.get("published_date", ""))), reverse=True)
    layer1_core: List[Dict[str, Any]] = []
    for d in doc_candidates:
        if len(layer1_core) >= LIMITS["LAYER1_CORE_MAX"]:
            break
        if d["_core_score"] >= 15 or d["snapshot_id"] in basket_doc_ids:
            layer1_core.append(d)
            used_sids.add(d["snapshot_id"])

    counter_pool = [d for d in doc_candidates if d["snapshot_id"] not in used_sids] + [
        m for m in macro_candidates if m["_counter_score"] >= 20
    ]
    counter_pool.sort(key=lambda x: (x["_counter_score"], str(x.get("published_date", ""))), reverse=True)
    layer3_counter: List[Dict[str, Any]] = []
    for item in counter_pool:
        if len(layer3_counter) >= LIMITS["LAYER3_COUNTER_MAX"]:
            break
        if item["_counter_score"] >= 14:
            layer3_counter.append(item)
            used_sids.add(item["snapshot_id"])

    cross_pool = [d for d in doc_candidates if d["snapshot_id"] not in used_sids]
    cross_pool.sort(key=lambda x: (x["_cross_score"], x["_core_score"]), reverse=True)
    layer2_cross: List[Dict[str, Any]] = []
    for d in cross_pool:
        if len(layer2_cross) >= LIMITS["LAYER2_CROSS_MAX"]:
            break
        if d["_cross_score"] >= 12 or d["_core_score"] >= 12:
            layer2_cross.append(d)
            used_sids.add(d["snapshot_id"])

    macro_candidates.sort(
        key=lambda x: (max(x["_core_score"], x["_counter_score"]), str(x.get("published_date", ""))),
        reverse=True,
    )
    macro_series = [
        m for m in macro_candidates if m["_core_score"] >= 12 or m["_counter_score"] >= 20
    ][: LIMITS["MAX_MACRO_SERIES_RECOMMENDED"]]

    return {
        "priority_notebooks": priority_notebooks,
        "cross_notebooks": nb_bundle["cross_notebooks"],
        "all_notebooks": nb_bundle["all_notebooks"],
        "layer1_core": layer1_core,
        "layer2_cross": layer2_cross,
        "layer3_counter": layer3_counter,
        "macro_series": macro_series,
        "counterpart_series_ids": counterpart_series_set[:10],
        "pitfall_notes": pitfall_notes[:6],
    }


def extract_diff_updates_since_history(
    parent_history: Dict[str, Any],
    snapshot_df: pd.DataFrame,
    topics_df: pd.DataFrame,
    regions_df: Optional[pd.DataFrame] = None,
    registry_df: Optional[pd.DataFrame] = None,
) -> Dict[str, Any]:
    """定点観測用: 親履歴の base_date 以降の新着資料・監視統計系列・発火シグナル・地域コンテキストを統合抽出する（S-5修正）."""
    base_str = str(parent_history.get("base_date") or parent_history.get("created_at") or "").strip()[:10]
    base_dt = _parse_date_safe(base_str)
    cat_l2 = str(parent_history.get("category_l2", "")).strip()
    cat_l1 = str(parent_history.get("category_l1", "")).strip()
    hid = str(parent_history.get("history_id", "")).strip()
    watch_series_set = {c.upper() for c in parse_csv_tokens(parent_history.get("watch_series_ids"))}
    watch_kw_lower = [k.lower() for k in parse_csv_tokens(parent_history.get("watch_keywords")) if len(k) >= 2]
    macro_db_ids = get_macro_db_ids(registry_df if registry_df is not None else pd.DataFrame())

    prev_ids: Set[str] = set()
    prev_notebooks: List[str] = []
    try:
        parsed_prev = json.loads(str(parent_history.get("selected_sources_json", "{}") or "{}"))
        if isinstance(parsed_prev, dict):
            for k in ("layer1_ids", "layer2_ids", "layer3_ids", "doc_ids"):
                for sid in parsed_prev.get(k, []) or []:
                    prev_ids.add(str(sid))
            for nb in parsed_prev.get("priority_notebooks", []) or []:
                norm = normalize_notebook_name(str(nb))
                if norm and norm not in prev_notebooks:
                    prev_notebooks.append(norm)
        elif isinstance(parsed_prev, list):
            for item in parsed_prev:
                if isinstance(item, dict) and item.get("snapshot_id"):
                    prev_ids.add(str(item["snapshot_id"]))
                elif isinstance(item, str):
                    prev_ids.add(item)
    except Exception:
        pass

    region_meta = lookup_region_meta(str(parent_history.get("region_path", "")), regions_df)
    cat_tokens = _extract_tokens(cat_l2) + _extract_tokens(cat_l1)

    new_docs: List[Dict[str, Any]] = []
    watch_macro_series: List[Dict[str, Any]] = []
    counterpart_series_ids: List[str] = []
    pitfall_notes: List[str] = []

    if snapshot_df is not None and not snapshot_df.empty:
        for _, row in snapshot_df.iterrows():
            rec = row.to_dict()
            sid = str(rec.get("snapshot_id", "")).strip()
            db_id = str(rec.get("db_id", "")).strip()
            doc_code_upper = str(rec.get("doc_or_series_id", "")).strip().upper()
            if not sid:
                continue

            # S-5: 監視対象の統計 Series_ID は日付に関わらず最新スナップショットを必ず復元
            if db_id in macro_db_ids and doc_code_upper and doc_code_upper in watch_series_set:
                watch_macro_series.append(rec)
                for cp in parse_csv_tokens(rec.get("counterpart_refs")):
                    if cp.upper() not in counterpart_series_ids:
                        counterpart_series_ids.append(cp.upper())
                pa = str(rec.get("pitfall_or_anchor_note", "")).strip()
                if pa and pa not in pitfall_notes:
                    pitfall_notes.append(f"[{doc_code_upper}] {pa}")
                continue

            if sid in prev_ids:
                continue
            pub_dt = _parse_date_safe(rec.get("published_date"))
            if base_dt and pub_dt and pub_dt < base_dt:
                continue

            hay = f"{rec.get('title', '')} {rec.get('category_tags', '')} {rec.get('source_sheet', '')} {rec.get('region_tags', '')}".lower()
            matched_watch_kw = any(kw in hay for kw in watch_kw_lower)
            matched_cat = any(tok in hay for tok in cat_tokens)
            if matched_watch_kw or matched_cat:
                new_docs.append(rec)

    new_signals: List[Dict[str, Any]] = []
    if topics_df is not None and not topics_df.empty:
        for _, row in topics_df.iterrows():
            rec = row.to_dict()
            det_dt = _parse_date_safe(rec.get("detected_date"))
            if base_dt and det_dt and det_dt < base_dt:
                continue

            matched_watch_id = hid and (hid in str(rec.get("matched_watch_history_id", "")))
            sig_codes = {c.upper() for c in parse_csv_tokens(rec.get("matched_macro_codes"))}
            matched_series = bool(watch_series_set and (sig_codes & watch_series_set))
            hay_sig = f"{rec.get('title', '')} {rec.get('summary', '')} {rec.get('why_now', '')}".lower()
            matched_kw = any(kw in hay_sig for kw in watch_kw_lower)
            matched_cat = (
                (cat_l2 and str(rec.get("category_l2", "")).strip() == cat_l2)
                or (cat_l1 and str(rec.get("category_l1", "")).strip() == cat_l1)
            )
            if matched_watch_id or matched_series or matched_kw or matched_cat:
                new_signals.append(rec)
                for cp in parse_csv_tokens(rec.get("counterpart_series_ids")):
                    if cp.upper() not in counterpart_series_ids:
                        counterpart_series_ids.append(cp.upper())
                pf = str(rec.get("interpretation_pitfalls", "") or "").strip()
                if pf and pf not in pitfall_notes:
                    pitfall_notes.append(pf)

    new_docs.sort(key=lambda x: str(x.get("published_date", "")), reverse=True)
    new_signals.sort(key=lambda x: safe_int(x.get("total_score_100"), 0), reverse=True)
    return {
        "since_date": base_str or "前回調査日",
        "new_docs": new_docs[:10],
        "new_signals": new_signals[:8],
        "prev_notebooks": prev_notebooks,
        "region_meta": region_meta,
        "watch_macro_series": watch_macro_series[: LIMITS["MAX_MACRO_SERIES_RECOMMENDED"]],
        "counterpart_series_ids": counterpart_series_ids[:10],
        "pitfall_notes": pitfall_notes[:6],
    }
