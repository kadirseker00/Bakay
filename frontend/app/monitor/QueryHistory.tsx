"use client";

import { useEffect, useState } from "react";
import { ChevronLeft, ChevronRight, MessageSquare, RefreshCw, Search } from "lucide-react";
import type { Query } from "./page";
import panel from "./monitor.module.css";
import styles from "./query-history.module.css";

const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
type Filters = { search: string; start: string; end: string };
type History = { items: Query[]; total: number; page: number; pages: number; page_size: number };
const emptyFilters: Filters = { search: "", start: "", end: "" };
const number = (value: number) => value.toLocaleString("tr-TR");

export default function QueryHistory({ detailsEnabled, renderItems }: {
  detailsEnabled: boolean;
  renderItems: (items: Query[]) => React.ReactNode;
}) {
  const [draft, setDraft] = useState(emptyFilters);
  const [filters, setFilters] = useState(emptyFilters);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(25);
  const [revision, setRevision] = useState(0);
  const [data, setData] = useState<History | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setError(""); setData(null);
    const params = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
    if (detailsEnabled && filters.search) params.set("search", filters.search);
    if (filters.start) params.set("start_date", filters.start);
    if (filters.end) params.set("end_date", filters.end);
    async function load() {
      try {
        const response = await fetch(`${API}/monitor/queries?${params}`, {
          credentials: "include", cache: "no-store", signal: controller.signal,
        });
        if (response.status === 401) throw new Error("Oturumunuz sona erdi. Yeniden giriş yapın.");
        if (!response.ok) throw new Error("Soru geçmişi alınamadı. Yenile düğmesiyle tekrar deneyin.");
        const result: History = await response.json();
        if (!controller.signal.aborted) { setData(result); setPage(result.page); }
      } catch (caught) {
        if (!controller.signal.aborted) setError(caught instanceof Error ? caught.message : "Bağlantı kurulamadı.");
      } finally { if (!controller.signal.aborted) setLoading(false); }
    }
    void load();
    return () => controller.abort();
  }, [page, pageSize, filters, revision, detailsEnabled]);

  function apply(event: React.FormEvent) {
    event.preventDefault();
    if (draft.start && draft.end && draft.start > draft.end) {
      setError("Başlangıç tarihi bitiş tarihinden sonra olamaz."); return;
    }
    setPage(1); setFilters({ ...draft, search: draft.search.trim() });
  }

  function reset() {
    setDraft(emptyFilters); setFilters({ ...emptyFilters }); setPage(1);
  }

  return <section id="queries" className={panel.panel} aria-labelledby="query-history-title">
    <div className={panel.panelTitle}>
      <div><h2 id="query-history-title">Tüm sorular</h2><p>Tüm zamanlara ait soru geçmişi · üstteki özet döneminden bağımsızdır</p></div>
      <MessageSquare size={20} />
    </div>
    <form className={styles.filters} onSubmit={apply}>
      <label className={styles.search}>Soru, yanıt veya IP ara
        <input type="search" value={draft.search} maxLength={200} disabled={!detailsEnabled}
          placeholder={detailsEnabled ? "Örn. ders saydırma" : "Arama için sorgu ayrıntıları açılmalı"}
          onChange={event => setDraft({ ...draft, search: event.target.value })} />
      </label>
      <label>Başlangıç tarihi<input type="date" value={draft.start} max={draft.end || "9999-12-30"}
        onChange={event => setDraft({ ...draft, start: event.target.value })} /></label>
      <label>Bitiş tarihi<input type="date" value={draft.end} min={draft.start || undefined} max="9999-12-30"
        onChange={event => setDraft({ ...draft, end: event.target.value })} /></label>
      <button type="submit"><Search size={16} /> Ara</button>
      <button type="button" onClick={reset}>Tüm zamanlar</button>
    </form>
    <div className={styles.summary}>
      <span>Tarihler Bişkek saatine göredir. Başlangıç ve bitiş günleri dahildir.</span>
      <button type="button" onClick={() => setRevision(value => value + 1)} disabled={loading}>
        <RefreshCw size={15} className={loading ? panel.spin : ""} /> Yenile
      </button>
    </div>
    {error && <p className={panel.error} role="alert">{error}</p>}
    <div aria-busy={loading}>
      {loading ? <p className={panel.empty} role="status">Sorular yükleniyor…</p> : data && renderItems(data.items)}
    </div>
    <div className={styles.pagination}>
      <span role="status">{data ? <>{number(data.total)} kayıt · {data.total ? number((data.page - 1) * data.page_size + 1) : 0}–{number(Math.min(data.page * data.page_size, data.total))} gösteriliyor</> : ""}</span>
      <label>Sayfa başına<select value={pageSize} onChange={event => { setPageSize(Number(event.target.value)); setPage(1); }}>
        {[25, 50, 100].map(size => <option value={size} key={size}>{size}</option>)}
      </select></label>
      <nav aria-label="Soru geçmişi sayfaları">
        <button type="button" disabled={loading || !data || data.page <= 1} onClick={() => setPage(1)}>İlk</button>
        <button type="button" aria-label="Önceki sayfa" disabled={loading || !data || data.page <= 1}
          onClick={() => setPage((data?.page || 1) - 1)}><ChevronLeft size={17} /></button>
        <span>{data ? `${number(data.page)} / ${number(data.pages)}` : "—"}</span>
        <button type="button" aria-label="Sonraki sayfa" disabled={loading || !data || data.page >= data.pages}
          onClick={() => setPage((data?.page || 1) + 1)}><ChevronRight size={17} /></button>
        <button type="button" disabled={loading || !data || data.page >= data.pages} onClick={() => setPage(data?.pages || 1)}>Son</button>
      </nav>
    </div>
  </section>;
}
