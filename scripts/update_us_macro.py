#!/usr/bin/env python3
"""自動查核並更新美國總經最新數據（FRED 公開 CSV 來源）。

使用方式：
  python scripts/update_us_macro.py

特點：
- 零外部套件依賴（僅使用 Python 標準函式庫）
- 自動抓取 FRED 公開官方序列（FOMC 利率區間、CPI、GDP、NFP/失業率、PCE、2Y/10Y 美債殖利率、HY OAS）
- 僅在取得比現有資料更新（或同日修正）的官方數值時才更新，並自動寫入資料基準日期
- 任一序列若暫時逾時或無法連線，將保留現有數值，不破壞既有資料
"""

from __future__ import annotations

import csv
import io
import json
import sys
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = ROOT / "data" / "us_macro_latest.json"
FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
TZ_TAIPEI = timezone(timedelta(hours=8))


def fetch_fred_series(series_id: str, timeout: int = 25) -> List[Tuple[str, float]]:
    """從 FRED 公開 CSV 端點抓取序列，回傳 [(YYYY-MM-DD, float_value), ...]（略過缺失值 '.'）。"""
    url = FRED_CSV_URL.format(series_id=series_id)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "taiwan-macro-dashboard-updater/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        text = resp.read().decode("utf-8", errors="replace")

    rows: List[Tuple[str, float]] = []
    reader = csv.reader(io.StringIO(text))
    next(reader, None)  # skip header
    for row in reader:
        if len(row) < 2:
            continue
        date_str, val_str = row[0].strip(), row[1].strip()
        if not date_str or not val_str or val_str == ".":
            continue
        try:
            rows.append((date_str, float(val_str)))
        except ValueError:
            continue
    return rows


def safe_fetch(series_id: str) -> Optional[List[Tuple[str, float]]]:
    try:
        data = fetch_fred_series(series_id)
        if data:
            print(f"[OK] {series_id}: latest {data[-1][0]} = {data[-1][1]}")
            return data
    except Exception as exc:
        print(f"[WARN] 無法取得 FRED {series_id}: {exc}", file=sys.stderr)
    return None


def fmt_date_slash(iso_date: str) -> str:
    return iso_date.replace("-", "/")


def calc_yoy(series: List[Tuple[str, float]]) -> Optional[float]:
    """計算月資料最新一期的年增率（%），比對 12 個月前同月數值。"""
    if len(series) < 2:
        return None
    latest_date, latest_val = series[-1]
    try:
        y, m, d = latest_date.split("-")
        target_prefix = f"{int(y) - 1:04d}-{m}-"
    except ValueError:
        return None
    for dt, val in reversed(series[:-1]):
        if dt.startswith(target_prefix) and val != 0:
            return (latest_val - val) / val * 100.0
    return None


def calc_mom(series: List[Tuple[str, float]]) -> Optional[float]:
    if len(series) < 2 or series[-2][1] == 0:
        return None
    return (series[-1][1] - series[-2][1]) / series[-2][1] * 100.0


def main() -> int:
    if not DATA_FILE.exists():
        print(f"[ERR] 找不到資料檔：{DATA_FILE}", file=sys.stderr)
        return 1

    payload = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    items = payload.setdefault("items", {})
    changed = False

    # 1. FOMC 聯邦資金利率目標區間 (DFEDTARL / DFEDTARU)
    tar_l = safe_fetch("DFEDTARL")
    tar_u = safe_fetch("DFEDTARU")
    if tar_l and tar_u:
        dt = tar_u[-1][0]
        low, high = tar_l[-1][1], tar_u[-1][1]
        cur = items.get("fomc", {})
        if dt > cur.get("asOfDate", ""):
            prev_low, prev_high = None, None
            for d_l, v_l in reversed(tar_l[:-1]):
                if abs(v_l - low) > 1e-6:
                    prev_low = v_l
                    break
            for d_u, v_u in reversed(tar_u[:-1]):
                if abs(v_u - high) > 1e-6:
                    prev_high = v_u
                    break
            action = "利率維持"
            tag, tag_cls = "觀望 · 按兵不動", "tag-neutral"
            if prev_high is not None:
                diff_bp = round((high - prev_high) * 100)
                if diff_bp > 0:
                    action = f"升息 {diff_bp}bps 至"
                    tag, tag_cls = "偏鷹 · 升息循環", "tag-bear"
                elif diff_bp < 0:
                    action = f"降息 {abs(diff_bp)}bps 至"
                    tag, tag_cls = "偏鴿 · 降息循環", "tag-bull"
            prev_str = (
                f"{prev_low:.2f}%~{prev_high:.2f}%"
                if prev_low is not None and prev_high is not None
                else "見 Fed 官網"
            )
            items["fomc"] = {
                "asOfDate": dt,
                "val": f"{action} {low:.2f}%~{high:.2f}%",
                "tag": tag,
                "tagClass": tag_cls,
                "analysis": f"依據 FRED 官方聯邦資金利率目標區間自動同步更新，最新區間為 {low:.2f}%~{high:.2f}%。",
                "prev": f"基準日：{fmt_date_slash(dt)}（FRED）｜ 前次區間：{prev_str}",
            }
            changed = True

    # 2. CPI 物價指數 (CPIAUCSL / CPILFESL)
    cpi = safe_fetch("CPIAUCSL")
    core_cpi = safe_fetch("CPILFESL")
    if cpi and core_cpi:
        dt = cpi[-1][0]
        cur = items.get("cpi", {})
        if dt > cur.get("asOfDate", ""):
            yoy = calc_yoy(cpi)
            core_yoy = calc_yoy(core_cpi)
            mom = calc_mom(cpi)
            core_mom = calc_mom(core_cpi)
            ym = f"{int(dt.split('-')[1])} 月"
            if yoy is not None and core_yoy is not None:
                val_str = f"{ym}年增 {yoy:.1f}% (核心 {core_yoy:.1f}%)"
                tag = "通膨偏熱" if core_yoy >= 3.0 else ("通膨溫和" if core_yoy <= 2.3 else "中性盤整")
                tag_cls = "tag-bear" if core_yoy >= 3.0 else ("tag-bull" if core_yoy <= 2.3 else "tag-neutral")
            else:
                val_str = f"{ym}月增 {mom:+.1f}% (核心 {core_mom:+.1f}%)" if (mom is not None and core_mom is not None) else f"{ym} CPI 已更新"
                tag, tag_cls = "通膨追蹤", "tag-neutral"
            mom_desc = f"月增 {mom:+.1f}%、核心月增 {core_mom:+.1f}%" if (mom is not None and core_mom is not None) else "詳見 BLS 官網"
            items["cpi"] = {
                "asOfDate": dt,
                "val": val_str,
                "tag": tag,
                "tagClass": tag_cls,
                "analysis": f"依 BLS / FRED 最新數據同步：{mom_desc}，持續牽動 Fed 利率路徑與市場通膨定價。",
                "prev": f"基準日：{fmt_date_slash(dt)}（FRED CPIAUCSL）",
            }
            changed = True

    # 3. GDP 國內生產毛額 (A191RL1Q225SBEA)
    gdp = safe_fetch("A191RL1Q225SBEA")
    if gdp:
        dt, val = gdp[-1]
        cur = items.get("gdp", {})
        if dt > cur.get("asOfDate", ""):
            prev_val = gdp[-2][1] if len(gdp) >= 2 else None
            q = (int(dt.split("-")[1]) - 1) // 3 + 1
            tag = "強韌擴張" if val >= 2.5 else ("溫和成長" if val >= 1.0 else "成長放緩")
            tag_cls = "tag-bull" if val >= 2.0 else ("tag-neutral" if val >= 0.5 else "tag-bear")
            items["gdp"] = {
                "asOfDate": dt,
                "val": f"Q{q} 年化 {val:+.1f}%",
                "tag": tag,
                "tagClass": tag_cls,
                "analysis": f"依 BEA / FRED 最新實質 GDP 季增年率同步更新，反映美國整體經濟動能。",
                "prev": f"基準日：{fmt_date_slash(dt)}（FRED）｜ 前季：{prev_val:+.1f}%" if prev_val is not None else f"基準日：{fmt_date_slash(dt)}（FRED）",
            }
            changed = True

    # 4. 非農就業數據 (PAYEMS / UNRATE)
    payems = safe_fetch("PAYEMS")
    unrate = safe_fetch("UNRATE")
    if payems and unrate and len(payems) >= 2:
        dt = payems[-1][0]
        cur = items.get("nfp", {})
        if dt > cur.get("asOfDate", ""):
            diff_k = payems[-1][1] - payems[-2][1]  # thousands
            diff_w = diff_k / 10.0  # 萬人
            ur = unrate[-1][1]
            prev_ur = unrate[-2][1] if len(unrate) >= 2 else None
            ym = f"{int(dt.split('-')[1])} 月"
            sign_label = f"新增 {diff_w:.1f} 萬人" if diff_w >= 0 else f"減 {abs(diff_w):.1f} 萬人"
            tag = "就業穩健" if diff_k >= 100 and ur <= 4.2 else ("顯著降溫" if diff_k < 50 else "溫和放緩")
            tag_cls = "tag-bull" if diff_k >= 100 and ur <= 4.2 else ("tag-bear" if diff_k < 0 else "tag-neutral")
            items["nfp"] = {
                "asOfDate": dt,
                "val": f"{ym}{sign_label} / 失業率 {ur:.1f}%",
                "tag": tag,
                "tagClass": tag_cls,
                "analysis": f"依 BLS / FRED 最新就業報告同步更新（非農月變動 {diff_k:+.0f} 千人，失業率 {ur:.1f}%）。",
                "prev": f"基準日：{fmt_date_slash(dt)}（FRED PAYEMS/UNRATE）" + (f"｜ 前月失業率：{prev_ur:.1f}%" if prev_ur is not None else ""),
            }
            changed = True

    # 5. PCE 物價指數 (PCEPI / PCEPILFE)
    pce = safe_fetch("PCEPI")
    core_pce = safe_fetch("PCEPILFE")
    if pce and core_pce:
        dt = core_pce[-1][0]
        cur = items.get("pce", {})
        if dt > cur.get("asOfDate", ""):
            yoy = calc_yoy(pce)
            core_yoy = calc_yoy(core_pce)
            core_mom = calc_mom(core_pce)
            ym = f"{int(dt.split('-')[1])} 月"
            if core_yoy is not None and yoy is not None:
                tag = "通膨偏高" if core_yoy >= 2.8 else ("通膨受控" if core_yoy <= 2.3 else "溫和黏著")
                tag_cls = "tag-bear" if core_yoy >= 2.8 else ("tag-bull" if core_yoy <= 2.3 else "tag-neutral")
                items["pce"] = {
                    "asOfDate": dt,
                    "val": f"{ym}核心年增 {core_yoy:.1f}% (總體 {yoy:.1f}%)",
                    "tag": tag,
                    "tagClass": tag_cls,
                    "analysis": f"依 BEA / FRED 最新 PCE 數據同步更新（核心月增 {core_mom:+.2f}%），為 Fed 最重視之通膨指標。" if core_mom is not None else "依 BEA / FRED 最新 PCE 數據同步更新。",
                    "prev": f"基準日：{fmt_date_slash(dt)}（FRED PCEPILFE）",
                }
                changed = True

    # 6. 2Y 美債 − Fed 基準利率 (DGS2)
    dgs2 = safe_fetch("DGS2")
    if dgs2 and tar_l and tar_u:
        dt, y2 = dgs2[-1]
        mid_fed = (tar_l[-1][1] + tar_u[-1][1]) / 2.0
        spread_bp = round((y2 - mid_fed) * 100)
        cur = items.get("spread-2y", {})
        if dt > cur.get("asOfDate", ""):
            tag = "續押升息警戒" if spread_bp >= 50 else ("定價降息" if spread_bp <= -50 else "政策均衡")
            tag_cls = "tag-bear" if abs(spread_bp) >= 60 else "tag-neutral"
            items["spread-2y"] = {
                "asOfDate": dt,
                "val": f"{spread_bp:+d} bp (2Y {y2:.2f}%)",
                "tag": tag,
                "tagClass": tag_cls,
                "analysis": f"2Y 美債殖利率 {y2:.2f}% 對比聯邦資金利率中值 {mid_fed:.2f}%，反映債市對未來利率路徑定價。",
                "prev": f"基準日：{fmt_date_slash(dt)}（FRED DGS2）",
            }
            changed = True

    # 7. 高收益債利差 (BAMLH0A0HYM2)
    hy = safe_fetch("BAMLH0A0HYM2")
    if hy:
        dt, val = hy[-1]
        cur = items.get("hy-oas", {})
        if dt > cur.get("asOfDate", ""):
            prev_val = hy[-2][1] if len(hy) >= 2 else None
            tag = "信用警戒" if val >= 4.0 else ("借貸趨貴" if val >= 3.5 else "信用平穩")
            tag_cls = "tag-bear" if val >= 4.0 else ("tag-neutral" if val >= 3.5 else "tag-bull")
            items["hy-oas"] = {
                "asOfDate": dt,
                "val": f"{val:.2f}%",
                "tag": tag,
                "tagClass": tag_cls,
                "analysis": f"ICE BofA 高收益債選擇權調整利差最新報 {val:.2f}%，持續監控企業再融資成本與信用門檻。",
                "prev": f"基準日：{fmt_date_slash(dt)}（FRED BAMLH0A0HYM2）" + (f"｜ 前日：{prev_val:.2f}%" if prev_val is not None else ""),
            }
            changed = True

    # 8. 10Y 美債殖利率 (DGS10) 供 ERP 參考
    dgs10 = safe_fetch("DGS10")
    if dgs10:
        dt, y10 = dgs10[-1]
        cur = items.get("erp", {})
        if dt > cur.get("asOfDate", ""):
            tag = "估值高壓" if y10 >= 4.8 else ("偏緊觀察" if y10 >= 4.3 else "緩衝尚可")
            tag_cls = "tag-bear" if y10 >= 4.8 else ("tag-neutral" if y10 >= 4.3 else "tag-bull")
            items["erp"] = {
                "asOfDate": dt,
                "val": f"10Y 美債 {y10:.2f}% (ERP 偏薄)",
                "tag": tag,
                "tagClass": tag_cls,
                "analysis": f"10Y 美債殖利率最新收 {y10:.2f}%；長債利率高檔直接壓縮美股盈餘殖利率溢價（ERP）空間。",
                "prev": f"基準日：{fmt_date_slash(dt)}（FRED DGS10）｜ 歷史 ERP 均值：約 +2.5~3.5 pp",
            }
            changed = True

    today_str = datetime.now(TZ_TAIPEI).strftime("%Y-%m-%d")
    if changed:
        payload["updatedAt"] = today_str
        DATA_FILE.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"[DONE] 已更新 {DATA_FILE}，基準日：{today_str}")
    else:
        print(f"[INFO] 目前資料已是最新（基準日：{payload.get('updatedAt')}），無需覆寫。")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
