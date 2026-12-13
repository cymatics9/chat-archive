"""Portable offline HTML archive exporter (zero external CDN/http dependencies)."""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any, Callable

from chat_archive.db import (
    DEFAULT_MEDIA_ROOT,
    DEFAULT_PROJECT_ROOT,
    PACKAGE_DIR,
    snapshot_read_connection,
)
from chat_archive.message_text import archived_message_text
from chat_archive.reports import generate_conversation_report
from chat_archive.time_range import resolve_time_range, time_range_sql_clause

DEFAULT_ECHARTS_CANDIDATES = [
    PACKAGE_DIR / "assets" / "echarts.min.js",
    DEFAULT_PROJECT_ROOT / "frontend" / "node_modules" / "echarts" / "dist" / "echarts.min.js",
    DEFAULT_PROJECT_ROOT / "vendor" / "ChatLab" / "node_modules" / "echarts" / "dist" / "echarts.min.js",
]

INDEX_HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>__PAGE_TITLE__</title>
  <link rel="stylesheet" href="assets/style.css" />
</head>
<body>
  <div class="container">
    <header class="header">
      <div>
        <div class="badge" id="conv-badge"></div>
        <h1 id="conv-title"></h1>
        <p class="subtitle" id="conv-coverage"></p>
      </div>
      <div class="tabs">
        <button class="tab-btn active" data-tab="messages">聊天记录</button>
        <button class="tab-btn" data-tab="report">年度报告</button>
      </div>
    </header>

    <section id="tab-messages" class="panel">
      <div class="toolbar">
        <input type="search" id="local-search" placeholder="离线全文检索（支持关键词过滤）..." />
        <span class="count-label" id="msg-count-label"></span>
      </div>
      <div class="pager" id="pager-top"></div>
      <div id="messages-list" class="messages-list"></div>
      <div class="pager" id="pager-bottom"></div>
    </section>

    <section id="tab-report" class="panel hidden">
      <div class="kpi-grid" id="kpi-grid"></div>
      <div class="charts-grid">
        <div class="card">
          <h3>24 小时消息分布</h3>
          <div id="chart-hourly" class="chart-box"></div>
        </div>
        <div class="card">
          <h3>月度 / 日活跃分布</h3>
          <div id="chart-daily" class="chart-box"></div>
        </div>
        <div class="card">
          <h3>高频词排行</h3>
          <div id="chart-words" class="chart-box"></div>
        </div>
        <div class="card">
          <h3>活跃发送者排行</h3>
          <div id="chart-rank" class="chart-box"></div>
        </div>
      </div>
      <div class="card" style="margin-top:16px">
        <h3>高能时刻（10 分钟窗口峰值）</h3>
        <div id="highlights-box"></div>
      </div>
    </section>
  </div>

  <script src="assets/echarts.min.js"></script>
  <script src="data.js"></script>
  <script src="assets/app.js"></script>
</body>
</html>
"""

STYLE_CSS = """:root {
  --bg: #f4f6f9;
  --card: #ffffff;
  --text: #1e293b;
  --muted: #64748b;
  --border: #e2e8f0;
  --accent: #2563eb;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif;
  background: var(--bg);
  color: var(--text);
}
.container { max-width: 1120px; margin: 0 auto; padding: 20px; }
.header {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
  background: var(--card); border: 1px solid var(--border); border-radius: 12px;
  padding: 18px 22px; margin-bottom: 16px;
}
.badge {
  display: inline-block; font-size: 12px; font-weight: 600;
  padding: 2px 8px; border-radius: 999px; background: #e0e7ff; color: #3730a3;
  margin-bottom: 6px;
}
h1 { margin: 0; font-size: 22px; }
.subtitle { margin: 4px 0 0; color: var(--muted); font-size: 13px; }
.tabs { display: flex; gap: 8px; }
.tab-btn {
  padding: 8px 16px; border: 1px solid var(--border); border-radius: 8px;
  background: var(--card); cursor: pointer; font-weight: 600; color: var(--text);
}
.tab-btn.active { background: var(--accent); color: #fff; border-color: var(--accent); }
.panel.hidden { display: none; }
.toolbar {
  display: flex; gap: 12px; align-items: center; margin-bottom: 12px;
}
.toolbar input {
  flex: 1; padding: 10px 14px; border: 1px solid var(--border); border-radius: 8px;
  font-size: 14px; background: var(--card);
}
.count-label { font-size: 13px; color: var(--muted); }
.pager {
  display: flex; gap: 10px; align-items: center; justify-content: flex-end;
  margin: 8px 0; font-size: 13px; color: var(--muted);
}
.pager button {
  padding: 5px 12px; border: 1px solid var(--border); border-radius: 6px;
  background: var(--card); cursor: pointer; color: var(--text);
}
.pager button:disabled { opacity: 0.4; cursor: default; }
.messages-list { display: flex; flex-direction: column; gap: 10px; }
.msg-card {
  background: var(--card); border: 1px solid var(--border); border-radius: 10px;
  padding: 12px 16px;
}
.msg-card.system { background: #f8fafc; border-style: dashed; text-align: center; }
.msg-meta {
  display: flex; justify-content: space-between; font-size: 12px; color: var(--muted);
  margin-bottom: 6px;
}
.sender-chip { display: inline-flex; align-items: center; gap: 6px; font-weight: 600; color: var(--text); }
.avatar-placeholder {
  width: 22px; height: 22px; border-radius: 50%; background: #cbd5e1; color: #334155;
  display: inline-flex; align-items: center; justify-content: center; font-size: 11px; font-weight: 700;
}
.msg-body { white-space: pre-wrap; word-break: break-word; font-size: 14px; line-height: 1.55; }
.media-grid { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 8px; }
.media-item img {
  max-width: 260px; max-height: 220px; border-radius: 8px; border: 1px solid var(--border);
  display: block;
}
.media-missing {
  padding: 6px 10px; border-radius: 6px; background: #fef2f2; color: #991b1b;
  font-size: 12px; border: 1px solid #fecaca;
}
.kpi-grid {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 12px; margin-bottom: 16px;
}
.kpi {
  background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 14px;
}
.kpi-label { font-size: 12px; color: var(--muted); }
.kpi-val { font-size: 22px; font-weight: 700; margin-top: 4px; }
.charts-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(460px, 1fr)); gap: 16px; }
.card {
  background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px;
}
.card h3 { margin: 0 0 12px; font-size: 15px; }
.chart-box { width: 100%; height: 280px; }
.highlight-row {
  padding: 10px 0; border-bottom: 1px solid var(--border); font-size: 13px;
}
.highlight-row:last-child { border-bottom: none; }
"""

APP_JS = """(function () {
  var data = window.ARCHIVE_DATA || {};
  var conv = data.conversation || {};
  var msgs = data.messages || [];
  var report = data.report || {};
  var tr = data.time_range || report.time_range || {};

  function fmtTime(ms) {
    if (!ms || Number(ms) <= 0) return '时间未知';
    var d = new Date(ms);
    var pad = function (n) { return String(n).padStart(2, '0'); };
    return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) +
      ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
  }

  document.getElementById('conv-badge').textContent =
    (conv.platform === 'wechat' ? '微信' : 'QQ') + ' · ' + (conv.chat_type === 'group' ? '群聊' : '私聊') +
    (tr.label ? (' · ' + tr.label) : '');
  document.getElementById('conv-title').textContent = conv.title || '未命名会话';
  document.getElementById('conv-coverage').textContent =
    '统计范围: ' + (tr.label || '全时段') + ' · 库覆盖: ' +
    fmtTime(conv.coverage_start_ms) + ' ~ ' + fmtTime(conv.coverage_end_ms) +
    ' · 本包共 ' + msgs.length + ' 条消息（离线可搬迁归档）';

  var listEl = document.getElementById('messages-list');
  var countEl = document.getElementById('msg-count-label');
  var searchEl = document.getElementById('local-search');
  var pagerTop = document.getElementById('pager-top');
  var pagerBottom = document.getElementById('pager-bottom');
  var PAGE_SIZE = 200;
  var currentPage = 1;

  function makePager(totalItems) {
    var totalPages = Math.max(1, Math.ceil(totalItems / PAGE_SIZE));
    if (currentPage > totalPages) currentPage = totalPages;
    [pagerTop, pagerBottom].forEach(function (el) {
      if (!el) return;
      el.innerHTML = '';
      if (totalPages <= 1) return;
      var prev = document.createElement('button');
      prev.textContent = '上一页';
      prev.disabled = currentPage <= 1;
      prev.addEventListener('click', function () {
        if (currentPage > 1) { currentPage -= 1; renderMessages(searchEl.value, currentPage); }
      });
      var info = document.createElement('span');
      info.textContent = '第 ' + currentPage + ' / ' + totalPages + ' 页';
      var next = document.createElement('button');
      next.textContent = '下一页';
      next.disabled = currentPage >= totalPages;
      next.addEventListener('click', function () {
        if (currentPage < totalPages) { currentPage += 1; renderMessages(searchEl.value, currentPage); }
      });
      el.appendChild(prev);
      el.appendChild(info);
      el.appendChild(next);
    });
  }

  function renderMessages(filterText, pageNum) {
    if (typeof pageNum === 'number') currentPage = Math.max(1, pageNum);
    var kw = (filterText || '').trim().toLowerCase();
    var filtered = kw
      ? msgs.filter(function (m) {
          return (m.content_text || '').toLowerCase().indexOf(kw) !== -1 ||
            (m.sender_name || '').toLowerCase().indexOf(kw) !== -1;
        })
      : msgs;
    makePager(filtered.length);
    var startIdx = (currentPage - 1) * PAGE_SIZE;
    var slice = filtered.slice(startIdx, startIdx + PAGE_SIZE);
    countEl.textContent = '命中 ' + filtered.length + ' / 共 ' + msgs.length + ' 条';
    listEl.innerHTML = '';
    var frag = document.createDocumentFragment();
    slice.forEach(function (m) {
      var card = document.createElement('div');
      card.className = 'msg-card' + (m.msg_type === 'system' ? ' system' : '');

      var meta = document.createElement('div');
      meta.className = 'msg-meta';
      var chip = document.createElement('span');
      chip.className = 'sender-chip';
      var avatar = document.createElement('span');
      avatar.className = 'avatar-placeholder';
      avatar.textContent = (m.sender_name || '?').slice(0, 1).toUpperCase();
      chip.appendChild(avatar);
      chip.appendChild(document.createTextNode(m.sender_name || m.sender_uid));
      var timeSpan = document.createElement('span');
      timeSpan.textContent = fmtTime(m.timestamp_ms) + ' · ' + m.msg_type;
      meta.appendChild(chip);
      meta.appendChild(timeSpan);
      card.appendChild(meta);

      if (m.content_text) {
        var body = document.createElement('div');
        body.className = 'msg-body';
        body.textContent = m.content_text;
        card.appendChild(body);
      }

      if (m.media && m.media.length > 0) {
        var grid = document.createElement('div');
        grid.className = 'media-grid';
        m.media.forEach(function (med) {
          var item = document.createElement('div');
          item.className = 'media-item';
          if (med.rel_path) {
            var img = document.createElement('img');
            img.src = med.rel_path;
            img.alt = med.media_type || 'media';
            item.appendChild(img);
          } else {
            var miss = document.createElement('div');
            miss.className = 'media-missing';
            miss.textContent = '媒体缺失: ' + (med.error || 'NOT_FOUND');
            item.appendChild(miss);
          }
          grid.appendChild(item);
        });
        card.appendChild(grid);
      }
      frag.appendChild(card);
    });
    listEl.appendChild(frag);
  }

  renderMessages('', 1);
  searchEl.addEventListener('input', function () {
    renderMessages(searchEl.value, 1);
  });

  var chartsInitialized = false;
  function initReport() {
    if (chartsInitialized) return;
    chartsInitialized = true;
    var sum = report.summary || {};
    var kpis = [
      ['消息总数', sum.total_messages || 0],
      ['总字符数', sum.total_chars || 0],
      ['活跃天数', sum.active_days || 0],
      ['参与人数', sum.participant_count || 0],
      ['媒体附件', sum.media_attachments || 0],
      ['引用 / @', (sum.reply_count || 0) + ' / ' + (sum.mention_count || 0)]
    ];
    var kpiGrid = document.getElementById('kpi-grid');
    kpiGrid.innerHTML = '';
    kpis.forEach(function (pair) {
      var box = document.createElement('div');
      box.className = 'kpi';
      box.innerHTML = '<div class="kpi-label"></div><div class="kpi-val"></div>';
      box.querySelector('.kpi-label').textContent = pair[0];
      box.querySelector('.kpi-val').textContent = String(pair[1]);
      kpiGrid.appendChild(box);
    });

    if (window.echarts) {
      var hourly = report.hourly_distribution || [];
      var cHourly = window.echarts.init(document.getElementById('chart-hourly'));
      cHourly.setOption({
        tooltip: { trigger: 'axis' },
        xAxis: { type: 'category', data: hourly.map(function (x) { return x.hour + 'h'; }) },
        yAxis: { type: 'value' },
        series: [{ type: 'bar', data: hourly.map(function (x) { return x.count; }), itemStyle: { color: '#2563eb' } }]
      });

      var monthly = report.monthly_distribution || [];
      var daily = report.daily_heatmap || [];
      var useMonthly = monthly.length > 0 && tr.mode === 'year';
      var cDaily = window.echarts.init(document.getElementById('chart-daily'));
      cDaily.setOption({
        tooltip: { trigger: 'axis' },
        xAxis: { type: 'category', data: (useMonthly ? monthly.map(function (x) { return x.month; }) : daily.map(function (x) { return x.date; })) },
        yAxis: { type: 'value' },
        series: [{
          type: useMonthly ? 'bar' : 'line',
          smooth: true,
          data: (useMonthly ? monthly.map(function (x) { return x.count; }) : daily.map(function (x) { return x.count; })),
          itemStyle: { color: '#059669' }
        }]
      });

      var words = (report.top_words || []).slice(0, 15).reverse();
      var cWords = window.echarts.init(document.getElementById('chart-words'));
      cWords.setOption({
        tooltip: { trigger: 'axis' },
        grid: { left: 90, right: 20, top: 15, bottom: 25 },
        xAxis: { type: 'value' },
        yAxis: { type: 'category', data: words.map(function (x) { return x.word; }) },
        series: [{ type: 'bar', data: words.map(function (x) { return x.count; }), itemStyle: { color: '#7c3aed' } }]
      });

      var ranks = ((report.rankings && report.rankings.dragon_king) || []).slice(0, 10).reverse();
      var cRank = window.echarts.init(document.getElementById('chart-rank'));
      cRank.setOption({
        tooltip: { trigger: 'axis' },
        grid: { left: 120, right: 20, top: 15, bottom: 25 },
        xAxis: { type: 'value' },
        yAxis: { type: 'category', data: ranks.map(function (x) { return x.display_name; }) },
        series: [{ type: 'bar', data: ranks.map(function (x) { return x.message_count; }), itemStyle: { color: '#ea580c' } }]
      });
    }

    var hlBox = document.getElementById('highlights-box');
    hlBox.innerHTML = '';
    (report.highlight_moments || []).forEach(function (h) {
      var row = document.createElement('div');
      row.className = 'highlight-row';
      row.textContent = h.window_start_local + ' ~ ' + h.window_end_local +
        ' · ' + h.message_count + ' 条消息 · ' + (h.preview || []).join(' | ');
      hlBox.appendChild(row);
    });
  }

  document.querySelectorAll('.tab-btn').forEach(function (btn) {
    btn.addEventListener('click', function () {
      document.querySelectorAll('.tab-btn').forEach(function (b) { b.classList.remove('active'); });
      btn.classList.add('active');
      var target = btn.getAttribute('data-tab');
      document.getElementById('tab-messages').classList.toggle('hidden', target !== 'messages');
      document.getElementById('tab-report').classList.toggle('hidden', target !== 'report');
      if (target === 'report') {
        initReport();
      }
    });
  });

  if (window.location.hash === '#report') {
    var repBtn = document.querySelector('.tab-btn[data-tab="report"]');
    if (repBtn) repBtn.click();
  }
})();
"""


def _find_echarts_bundle() -> Path | None:
    env_path = os.environ.get("CHAT_ARCHIVE_ECHARTS_JS")
    if env_path and Path(env_path).is_file():
        return Path(env_path)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = Path(meipass) / "chat_archive" / "assets" / "echarts.min.js"
        if bundled.is_file():
            return bundled
    for cand in DEFAULT_ECHARTS_CANDIDATES:
        if cand.is_file():
            return cand
    return None


def _sanitize_external_urls(text: str) -> str:
    return text


def collect_snapshot_export_data(
    conn: sqlite3.Connection,
    conversation_id: int,
    output_dir: Path | str,
    media_root: Path | str | None = None,
    year: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    after_report_hook: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Read report, messages, and media inside ONE WAL MVCC snapshot and copy media locally."""
    tr = resolve_time_range(
        year=year,
        start_date=start_date,
        end_date=end_date,
        start_ms=start_ms,
        end_ms=end_ms,
    )
    out = Path(output_dir)
    out_media_dir = out / "media"
    out.mkdir(parents=True, exist_ok=True)
    out_media_dir.mkdir(parents=True, exist_ok=True)
    m_root = Path(media_root) if media_root is not None else DEFAULT_MEDIA_ROOT

    msg_clause, msg_params = time_range_sql_clause(tr, col="timestamp_ms")
    media_clause, media_params = time_range_sql_clause(tr, col="m.timestamp_ms")

    with snapshot_read_connection(conn) as snap_conn:
        report = generate_conversation_report(
            snap_conn,
            conversation_id,
            year=year,
            start_date=start_date,
            end_date=end_date,
            start_ms=start_ms,
            end_ms=end_ms,
        )
        if after_report_hook is not None:
            after_report_hook()
        rows = snap_conn.execute(
            f"""
            SELECT id, sender_uid, sender_name_snapshot, timestamp_ms, msg_type, content_text, status
            FROM messages
            WHERE conversation_id = ?{msg_clause}
            ORDER BY timestamp_ms ASC, id ASC
            """,
            [conversation_id, *msg_params],
        ).fetchall()
        conv = report["conversation"]
        texts = {
            int(row["id"]): archived_message_text(
                snap_conn, int(row["id"]), conv["platform"], row["msg_type"], str(row["content_text"] or "")
            )
            for row in rows
        }

        mrows = snap_conn.execute(
            f"""
            SELECT mm.message_id, mm.resource_index, ma.sha256, ma.media_type, ma.local_path,
                   ma.download_status, ma.last_error, ma.file_size
            FROM message_media mm
            JOIN messages m ON m.id = mm.message_id
            JOIN media_assets ma ON ma.id = mm.media_asset_id
            WHERE m.conversation_id = ?{media_clause}
            ORDER BY mm.message_id ASC, mm.resource_index ASC
            """,
            [conversation_id, *media_params],
        ).fetchall()

    media_by_msg: dict[int, list[dict[str, Any]]] = {}
    copied_rel_set: set[str] = set()
    copied_media_count = 0
    missing_media_count = 0

    best_slots: dict[tuple[int, int], Any] = {}
    rank = {"ready": 0, "pending": 1, "skipped_by_policy": 2, "failed": 3}
    for mr in mrows:
        key = (int(mr["message_id"]), int(mr["resource_index"]))
        prev = best_slots.get(key)
        if prev is None or rank.get(str(mr["download_status"]), 9) < rank.get(str(prev["download_status"]), 9):
            best_slots[key] = mr

    for (_mid_k, _r_idx_k), mr in sorted(best_slots.items()):
        rel_out: str | None = None
        if mr["download_status"] == "ready" and mr["local_path"]:
            src_file = m_root / mr["local_path"]
            if src_file.is_file():
                rel_dest = Path("media") / mr["local_path"]
                dest_file = out / rel_dest
                dest_file.parent.mkdir(parents=True, exist_ok=True)
                if not dest_file.is_file():
                    shutil.copy2(src_file, dest_file)
                rel_out = rel_dest.as_posix()
                if rel_out not in copied_rel_set:
                    copied_rel_set.add(rel_out)
                    copied_media_count += 1
        if rel_out is None:
            missing_media_count += 1
        mid = int(mr["message_id"])
        media_by_msg.setdefault(mid, []).append(
            {
                "media_type": mr["media_type"],
                "rel_path": rel_out,
                "sha256": mr["sha256"],
                "file_size": int(mr["file_size"] or 0),
                "download_status": mr["download_status"],
                "error": mr["last_error"],
            }
        )

    exported_msgs = [
        {
            "id": int(r["id"]),
            "sender_uid": str(r["sender_uid"]),
            "sender_name": str(r["sender_name_snapshot"] or r["sender_uid"]),
            "timestamp_ms": int(r["timestamp_ms"]),
            "msg_type": str(r["msg_type"]),
            "content_text": _sanitize_external_urls(texts[int(r["id"])]),
            "status": str(r["status"]),
            "media": media_by_msg.get(int(r["id"]), []),
        }
        for r in rows
    ]

    return {
        "conversation": conv,
        "time_range": tr.to_dict(),
        "time_range_obj": tr,
        "report": report,
        "messages": exported_msgs,
        "copied_media_files": copied_media_count,
        "missing_media_refs": missing_media_count,
    }


def export_portable_html(
    conn: sqlite3.Connection,
    conversation_id: int,
    output_dir: Path | str,
    media_root: Path | str | None = None,
    year: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    after_report_hook: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Export a self-contained, relocatable offline HTML + relative media package."""
    snap = collect_snapshot_export_data(
        conn,
        conversation_id,
        output_dir=output_dir,
        media_root=media_root,
        year=year,
        start_date=start_date,
        end_date=end_date,
        start_ms=start_ms,
        end_ms=end_ms,
        after_report_hook=after_report_hook,
    )
    conv = snap["conversation"]
    tr = snap["time_range_obj"]
    exported_msgs = snap["messages"]
    report = snap["report"]

    out = Path(output_dir)
    assets_dir = out / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    payload = {
        "conversation": conv,
        "time_range": snap["time_range"],
        "messages": exported_msgs,
        "report": report,
    }

    title_suffix = f" ({tr.label})" if tr.mode != "all" else ""
    (out / "index.html").write_text(
        INDEX_HTML_TEMPLATE.replace("__PAGE_TITLE__", html.escape(f"{conv['title']}{title_suffix} - 离线聊天归档")),
        encoding="utf-8",
    )
    (assets_dir / "style.css").write_text(STYLE_CSS, encoding="utf-8")
    (assets_dir / "app.js").write_text(APP_JS, encoding="utf-8")

    echarts_src = _find_echarts_bundle()
    if echarts_src is not None:
        shutil.copy2(echarts_src, assets_dir / "echarts.min.js")
    else:
        (assets_dir / "echarts.min.js").write_text("/* echarts bundle unavailable */", encoding="utf-8")

    data_js = "window.ARCHIVE_DATA = " + json.dumps(payload, ensure_ascii=False) + ";\n"
    (out / "data.js").write_text(data_js, encoding="utf-8")

    return {
        "format": "html",
        "output_dir": str(out.resolve()),
        "conversation_id": conversation_id,
        "time_range": snap["time_range"],
        "message_count": len(exported_msgs),
        "copied_media_files": snap["copied_media_files"],
        "missing_media_refs": snap["missing_media_refs"],
        "has_echarts_bundle": echarts_src is not None,
    }


def verify_portable_bundle(bundle_dir: Path | str) -> dict[str, Any]:
    """Static verification of a portable HTML export directory."""
    root = Path(bundle_dir)
    issues: list[str] = []

    index_file = root / "index.html"
    if not index_file.is_file():
        issues.append("Missing index.html")

    for file_path in [root / "index.html", root / "assets" / "style.css", root / "assets" / "app.js", root / "assets" / "echarts.min.js"]:
        if not file_path.is_file():
            issues.append(f"Missing required asset: {file_path.relative_to(root)}")
            continue
        if file_path.name == "echarts.min.js":
            if file_path.stat().st_size < 10_000:
                issues.append("assets/echarts.min.js is missing or stubbed (<10KB)")
            continue
        text = file_path.read_text(encoding="utf-8")
        if re.search(r"https?://", text, flags=re.IGNORECASE):
            issues.append(f"External http(s) URL found in {file_path.relative_to(root)}")

    data_js = root / "data.js"
    if not data_js.is_file():
        issues.append("Missing data.js")
    else:
        raw_js = data_js.read_text(encoding="utf-8")
        prefix = "window.ARCHIVE_DATA = "
        json_str = raw_js[len(prefix):].rstrip().rstrip(";") if raw_js.startswith(prefix) else raw_js
        data = json.loads(json_str)
        html_text = index_file.read_text(encoding="utf-8") if index_file.is_file() else ""
        for ref in re.findall(r'(?:src|href)="([^"]+)"', html_text):
            if not (root / ref).is_file():
                issues.append(f"Missing relative HTML asset reference: {ref}")
        for m in data.get("messages", []):
            for med in m.get("media", []):
                rp = med.get("rel_path")
                if rp and not (root / rp).is_file():
                    issues.append(f"Missing media file referenced in data.js: {rp}")

    return {"ok": len(issues) == 0, "issues": issues}
