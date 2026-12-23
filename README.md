# PitchPulse HK

自動化足球賽前數據與大細盤分析儀表板（參考香港賽馬會 HKJC 官方 GraphQL 賽事數據），主力分析：

- **FHL** — 半場入球大細（First-Half Goals O/U）
- **HIL** — 全場入球大細（Full-Time Goals O/U）
- **FCH** — 半場角球大細（First-Half Corners O/U）
- **CHL** — 全場角球大細（Full-Time Corners O/U）

同時整合香港賽馬會 **盤口參考數據**（**HAD 主客和**、**HDC 讓球**、**HHA 讓球主客和**），交叉分析強弱差距、和局機率、開放對攻／單邊壓迫訊號與半/全場大細盤線位偏差。

架構參考 `us-market-pulse`：以 GitHub Actions 定時抓取數據、結合近 14 日賽果均線與去水隱含機率、呼叫 Gemini AI 生成繁體中文分析報告，並推送 Discord Embed 通知，同時更新靜態前端（GitHub Pages）。

## 目錄結構

```text
pitch-pulse-hk/
├── .github/workflows/pitch-pulse.yml   # GitHub Actions 自動排程
├── config/leagues.json                 # 優先聯賽分級、市場代號及異動門檻
├── data/
│   ├── latest.json                     # 最新掃描數據與報告
│   ├── history.json                    # 近期更新歷史
│   └── state.json                      # 盤口線位快照（用於偵測跳盤/異動）
├── scripts/
│   ├── hkjc_queries.py                 # HKJC 官方白名單 GraphQL 查詢
│   ├── fetch_and_analyze.py            # 抓取、盤口交叉分析、Gemini 報告與 Discord 推送
│   └── requirements.txt
├── index.html / styles.css / app.js    # 靜態前端儀表板
└── .env.example
```

## 快速設定（GitHub Actions + Discord）

1. **GitHub Pages**：
   `Settings → Pages → Build and deployment → Deploy from a branch → main / (root)`
2. **設定 Secrets**（`Settings → Secrets and variables → Actions → New repository secret`）：
   - `GEMINI_API_KEY`：Google Gemini API Key（如未設定，系統會自動改用量化規則 fallback 報告）
   - `DISCORD_WEBHOOK_URL`：Discord Channel Webhook URL（所有每日簡報、定時更新及盤口異動統一經呢個 Webhook 推送）
3. **排程時間（HKT）**：
   - 高峰時段（`18:00–07:59 HKT`）：每 15 分鐘輕量檢查，遇跳盤/大賠率變動或冷卻時間已過即推送
   - 非高峰時段（`08:00–17:59 HKT`）：每小時檢查一次
   - 每日精選簡報：`15:00 HKT`、`20:30 HKT`、`00:30 HKT`

## 本地測試

```bash
python3 scripts/fetch_and_analyze.py --mode daily --force --dry-run-discord
```

> 免責聲明：本專案所提供之數據及分析僅供足球統計與資訊研究參考，不構成任何財務或投資建議。
