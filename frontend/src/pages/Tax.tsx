import { Fragment, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { ts, usd } from "../format";

const TAX_KINDS: { kind: string; label: string; hint: string }[] = [
  { kind: "tax_lots", label: "Tax lots", hint: "lot_id, portfolio, cusip, acquired, quantity (negative = short), adjusted_basis, acquisition_price[, holding_start, revised_issue_price]" },
  { kind: "trade_history", label: "Trade history (last 61 days+)", hint: "trade_id, portfolio, cusip, trade_date, side, quantity, price, instrument[, realized_gain, holding_start]" },
  { kind: "proposed_trades", label: "Proposed trades", hint: "trade_id, portfolio, cusip, trade_date, side, quantity, price, instrument[, lot_ids, lot_method, deep_in_the_money]" },
  { kind: "fund_map", label: "Portfolio → fund (taxpayer) map", hint: "portfolio, fund — wash sales apply across all portfolios of one taxpayer" },
  { kind: "tax_config", label: "Tax config per fund", hint: "fund[, state, federal_ordinary_rate, federal_lt_rate, state_rate (percent), state_conforms_to_wash_sale]" },
  { kind: "equivalence_groups", label: "Substantially-identical groups", hint: "group, cusip — tax-team decisions; these BLOCK (heuristic look-alikes only warn)" },
];

interface Batch { id: number; kind: string; filename: string; row_count: number }
interface Check { id: number; kind: string; as_of: string; summary: Record<string, number | string>; created_by: string; created_at: string; results?: any }

export default function Tax() {
  const [asOf, setAsOf] = useState("2026-12-18");
  const [checks, setChecks] = useState<Check[]>([]);
  const [batches, setBatches] = useState<Batch[]>([]);
  const [cur, setCur] = useState<Check | null>(null);
  const [taxpayers, setTaxpayers] = useState<string[]>([]);
  const [hv, setHv] = useState({ taxpayer: "", max_trades: "10", min_loss: "1000", include_carryforward: false });
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = () => {
    api.get<Check[]>("/api/tax/checks").then(setChecks).catch((e) => setErr(e.message));
    api.get<Batch[]>("/api/batches").then((b) => setBatches(b.filter((x) => TAX_KINDS.some((k) => k.kind === x.kind))));
    api.get<string[]>("/api/tax/taxpayers").then((t) => { setTaxpayers(t); setHv((h) => ({ ...h, taxpayer: h.taxpayer || t[0] || "" })); });
  };
  useEffect(load, []);

  const open = (id: number) => api.get<Check>(`/api/tax/checks/${id}`).then(setCur).catch((e) => setErr(e.message));

  const upload = async (kind: string, f: File) => {
    setErr(null); setMsg(null);
    const fd = new FormData();
    fd.append("file", f);
    try {
      const r = await api.post<{ batch: Batch }>(`/api/uploads/${kind}`, fd);
      setMsg(`${f.name}: batch #${r.batch.id}, ${r.batch.row_count} rows accepted.`);
      load();
    } catch (e) {
      const d = (e as ApiError).detail as { message?: string; errors?: { row: number; message: string }[] } | string;
      setErr(typeof d === "string" ? d : `${d?.message ?? "rejected"} ${(d?.errors ?? []).slice(0, 5).map((x) => `row ${x.row}: ${x.message}`).join("; ")}`);
    }
  };

  const run = async (path: string, body: object) => {
    setBusy(true); setErr(null); setMsg(null);
    try {
      const c = await api.post<Check>(path, { as_of: asOf, ...body });
      setCur(c);
      load();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const latest = (k: string) => batches.find((b) => b.kind === k);

  return (
    <>
      <div className="note">
        <b>Estimates, not tax advice.</b> Wash-sale matching follows §1091 as configured (61-day window across every portfolio of the
        same taxpayer). The substantially-identical policy, rates and state treatment must be confirmed by the tax team.
      </div>
      <div className="bar"><h1>Tax: wash sales &amp; harvesting</h1>
        <span>As of</span><input className="f" type="date" value={asOf} onChange={(e) => setAsOf(e.target.value)} />
      </div>
      {msg && <div className="note" style={{ color: "var(--ok)" }}>{msg}</div>}
      {err && <div className="err">{err}</div>}
      <div className="cols">
        <div className="panel">
          <h2>Tax inputs (latest batch of each is used)</h2>
          <table className="grid"><tbody>
            {TAX_KINDS.map((k) => {
              const b = latest(k.kind);
              return (
                <tr key={k.kind}>
                  <td><div className="b">{k.label}</div><div className="muted">{k.hint}</div></td>
                  <td className="nowrap mono">{b ? `#${b.id} · ${b.row_count} rows` : <span className="muted">none</span>}</td>
                  <td className="nowrap"><label className="btn">Choose CSV<input type="file" accept=".csv,text/csv" hidden onChange={(e) => { if (e.target.files?.[0]) upload(k.kind, e.target.files[0]); e.target.value = ""; }} /></label></td>
                </tr>
              );
            })}
          </tbody></table>
          <div className="body muted">Holdings (descriptions, coupons, prices) come from the latest holdings upload on the Data page.</div>
        </div>
        <div className="panel">
          <h2>Run</h2>
          <div className="body" style={{ display: "grid", gridTemplateColumns: "150px 1fr", gap: 6, alignItems: "center" }}>
            <span className="b">Check proposed trades</span>
            <button className="btn primary" disabled={busy} onClick={() => run("/api/tax/trade-check", {})}>{busy ? "Running…" : "Run wash-sale check"}</button>
            <span className="b" style={{ marginTop: 10 }}>Harvest plan</span><span />
            <span>Taxpayer (fund)</span>
            <select className="f" value={hv.taxpayer} onChange={(e) => setHv({ ...hv, taxpayer: e.target.value })}>
              {taxpayers.map((t) => <option key={t}>{t}</option>)}
            </select>
            <span>Max sales</span><input className="f" type="number" value={hv.max_trades} onChange={(e) => setHv({ ...hv, max_trades: e.target.value })} />
            <span>Min loss ($)</span><input className="f" type="number" value={hv.min_loss} onChange={(e) => setHv({ ...hv, min_loss: e.target.value })} />
            <span>Carryforward</span>
            <label><input type="checkbox" checked={hv.include_carryforward} onChange={(e) => setHv({ ...hv, include_carryforward: e.target.checked })} /> also harvest losses beyond this year's gains</label>
            <span />
            <button className="btn primary" disabled={busy || !hv.taxpayer} onClick={() => run("/api/tax/harvest", {
              taxpayer: hv.taxpayer, max_trades: Number(hv.max_trades), min_loss: Number(hv.min_loss), include_carryforward: hv.include_carryforward,
            })}>Plan harvest</button>
          </div>
          <h2>Previous runs</h2>
          <table className="grid">
            <thead><tr><th>#</th><th>Kind</th><th>As of</th><th>Summary</th><th>By</th><th>At</th></tr></thead>
            <tbody>{checks.map((c) => (
              <tr key={c.id} className="click" onClick={() => open(c.id)}>
                <td className="mono">{c.id}</td><td>{c.kind}</td><td className="mono">{c.as_of}</td>
                <td className="wrap">{c.kind === "trade_check" ? `${c.summary.wash_sales} wash sale(s) · ${usd(c.summary.disallowed_loss as number)} disallowed` : `${c.summary.taxpayer} · ${c.summary.selected} sale(s) · saves ${usd(c.summary.tax_saved as number)}`}</td>
                <td>{c.created_by}</td><td className="mono nowrap">{ts(c.created_at)}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      </div>
      {cur?.kind === "trade_check" && <TradeCheck c={cur} />}
      {cur?.kind === "harvest" && <Harvest c={cur} />}
    </>
  );
}

function TradeCheck({ c }: { c: Check }) {
  const [open, setOpen] = useState<string | null>(null);
  const s = c.summary as Record<string, number>;
  const trades = c.results.trades as any[];
  return (
    <>
      <div className="kpis">
        <div className="kpi hero"><div className={`v ${s.wash_sales ? "under" : ""}`}>{s.wash_sales}</div><div className="l">wash sale(s) of {s.trades} trades · check #{c.id}</div></div>
        <div className="kpi"><div className="v">{usd(s.disallowed_loss)}</div><div className="l">loss disallowed (moves to replacement basis)</div></div>
        <div className="kpi"><div className="v">{usd(s.realized_gain)}</div><div className="l">net realized gain / (loss)</div></div>
        <div className="kpi"><div className="v">{usd(s.ordinary_income)}</div><div className="l">ordinary income (market discount)</div></div>
        <div className="kpi"><div className="v">{s.warnings}</div><div className="l">warnings</div></div>
      </div>
      <div className="panel">
        <h2>Proposed trades — click a row for lots, matches and lot-method comparison</h2>
        <table className="grid">
          <thead><tr><th>Trade</th><th>Portfolio</th><th>Taxpayer</th><th>CUSIP</th><th>Side</th><th className="n">Qty</th><th>Result</th><th className="n">Gain/(loss)</th><th className="n">Disallowed</th><th>Clean repurchase</th><th>Method</th><th>Notes</th></tr></thead>
          <tbody>{trades.map((r) => {
            const t = r.trade;
            const status = r.errors.length ? "failed" : r.is_wash_sale ? "failed" : r.warnings.length ? "needs_review" : "ok";
            const label = r.errors.length ? "error" : r.is_wash_sale ? "wash sale" : r.warnings.length ? "warning" : "clean";
            return (
              <Fragment key={t.trade_id}>
                <tr className="click" onClick={() => setOpen(open === t.trade_id ? null : t.trade_id)}>
                  <td className="mono">{t.trade_id}</td><td>{t.portfolio}</td><td>{r.taxpayer}</td>
                  <td className="mono" title={r.description}>{t.cusip}</td><td>{t.side}{t.instrument !== "security" ? ` ${t.instrument}` : ""}</td>
                  <td className="n">{Number(t.quantity).toLocaleString()}</td>
                  <td><span className={`badge ${status}`}>{label}</span></td>
                  <td className="n">{usd(r.realized_gain)}</td><td className="n">{r.disallowed_loss ? usd(r.disallowed_loss) : "—"}</td>
                  <td className="mono">{r.earliest_clean_repurchase ?? "—"}</td>
                  <td>{r.lot_method_used}{better(r) ? <span className="chip sev-hi" title={`saves about ${usd(better(r)!.saves)} of estimated tax`}>try {better(r)!.method}</span> : null}</td>
                  <td className="wrap">{[...r.errors, ...r.warnings.map((w: any) => w.message)].join(" · ")}</td>
                </tr>
                {open === t.trade_id && (
                  <tr><td /><td colSpan={11}><TradeDetail r={r} /></td></tr>
                )}
              </Fragment>
            );
          })}</tbody>
        </table>
      </div>
    </>
  );
}

function TradeDetail({ r }: { r: any }) {
  return (
    <div style={{ display: "grid", gap: 8 }}>
      {r.description && <div className="muted">{r.description}</div>}
      {r.reliefs.length > 0 && (
        <table className="grid">
          <thead><tr><th>Lot</th><th>Holding from</th><th>Term</th><th className="n">Qty</th><th className="n">Basis</th><th className="n">Proceeds</th><th className="n">Gain/(loss)</th><th className="n">Ordinary (mkt disc.)</th><th className="n">Disallowed</th><th>Notes</th></tr></thead>
          <tbody>{r.reliefs.map((x: any, i: number) => (
            <tr key={i}><td className="mono">{x.lot_id}</td><td className="mono">{x.holding_start}</td><td>{x.term}</td><td className="n">{x.quantity.toLocaleString()}</td>
              <td className="n">{usd(x.basis)}</td><td className="n">{usd(x.proceeds)}</td><td className="n">{usd(x.gain)}</td>
              <td className="n">{x.ordinary_market_discount ? usd(x.ordinary_market_discount) : "—"}</td><td className="n">{x.disallowed_loss ? usd(x.disallowed_loss) : "—"}</td>
              <td className="wrap">{x.notes.join(" · ")}</td></tr>
          ))}</tbody>
        </table>
      )}
      {r.matches.length > 0 && (
        <table className="grid">
          <thead><tr><th>Loss sale</th><th>Lot</th><th>Replacement</th><th>Date</th><th>Instrument</th><th className="n">Qty</th><th className="n">Disallowed</th><th>Basis goes to</th><th>Holding period from</th><th>Rule</th></tr></thead>
          <tbody>{r.matches.map((m: any, i: number) => (
            <tr key={i}><td className="mono">{m.sale_trade_id}</td><td className="mono">{m.lot_id}</td><td className="mono">{m.replacement_ref}{m.replacement_proposed ? " (proposed)" : ""}</td>
              <td className="mono">{m.replacement_date}</td><td>{m.replacement_instrument}</td><td className="n">{m.quantity.toLocaleString()}</td>
              <td className="n">{usd(m.disallowed_loss)}</td><td className="mono">{m.basis_adjustment_to}</td><td className="mono">{m.holding_period_from}</td><td className="wrap">{m.rule}</td></tr>
          ))}</tbody>
        </table>
      )}
      {r.methods.length > 0 && (
        <table className="grid">
          <thead><tr><th>Lot method</th><th>Lots</th><th className="n">Gain/(loss)</th><th className="n">Short-term</th><th className="n">Long-term</th><th className="n">Ordinary</th><th className="n">Disallowed</th><th className="n">Est. tax</th></tr></thead>
          <tbody>{r.methods.map((m: any) => (
            <tr key={m.method} className={m.method === (better(r)?.method ?? r.lot_method_used) ? "b" : ""}>
              <td>{m.method}{m.method === r.lot_method_used ? " (used)" : ""}{m.method === better(r)?.method ? " ★ lower tax" : ""}</td><td className="mono wrap">{m.errors.length ? m.errors.join("; ") : m.lots.join(", ")}</td>
              <td className="n">{usd(m.realized_gain)}</td><td className="n">{usd(m.short_term)}</td><td className="n">{usd(m.long_term)}</td>
              <td className="n">{usd(m.ordinary_income)}</td><td className="n">{usd(m.disallowed_loss)}</td><td className="n">{usd(m.estimated_tax)}</td></tr>
          ))}</tbody>
        </table>
      )}
    </div>
  );
}

function Harvest({ c }: { c: Check }) {
  const s = c.summary as Record<string, number>;
  const cands = c.results.candidates as any[];
  const [all, setAll] = useState(false);
  const sorted = [...cands].sort((a, b) => Number(b.selected) - Number(a.selected) || b.unrealized_loss - a.unrealized_loss);
  const shown = all ? sorted : sorted.slice(0, sorted.filter((x) => x.selected).length + 20);
  return (
    <>
      <div className="kpis">
        <div className="kpi hero"><div className="v">{usd(s.tax_saved)}</div><div className="l">estimated tax saved · {String(c.summary.taxpayer)} · plan #{c.id}</div></div>
        <div className="kpi"><div className="v">{usd(s.realized_st)} / {usd(s.realized_lt)}</div><div className="l">gains realized this year (short / long)</div></div>
        <div className="kpi"><div className="v">{s.selected} of {s.candidates}</div><div className="l">loss lots selected</div></div>
        <div className="kpi"><div className="v">{usd(s.carryforward)}</div><div className="l">loss carried forward</div></div>
        <div className="kpi"><div className="v">{s.blocked}</div><div className="l">candidates hit by a wash sale</div></div>
      </div>
      <div className="panel">
        <h2>Loss lots — selected sales first · showing {shown.length} of {sorted.length}{" "}
          {sorted.length > shown.length || all ? <button className="btn" onClick={() => setAll(!all)}>{all ? "show fewer" : "show all"}</button> : null}</h2>
        <table className="grid">
          <thead><tr><th>Sell?</th><th>Lot</th><th>Portfolio</th><th>CUSIP</th><th>Term</th><th className="n">Unrealized loss</th><th className="n">Allowed</th><th className="n">Disallowed</th><th>Blocked by</th><th>Rebuy original from</th><th>Replacement ideas</th></tr></thead>
          <tbody>{shown.map((x) => (
            <tr key={x.lot.lot_id}>
              <td>{x.selected ? <span className="badge ok">sell</span> : <span className="badge absent">hold</span>}</td>
              <td className="mono">{x.lot.lot_id}</td><td>{x.lot.portfolio}</td><td className="mono" title={x.description}>{x.lot.cusip}</td><td>{x.term}</td>
              <td className="n">{usd(x.unrealized_loss)}</td><td className="n">{usd(x.allowed_loss)}</td><td className="n">{x.disallowed_loss ? usd(x.disallowed_loss) : "—"}</td>
              <td className="mono wrap">{x.blocked_by.join(", ") || "—"}</td><td className="mono">{x.selected ? x.repurchase_from ?? "—" : ""}</td>
              <td className="wrap">{x.replacements.length
                ? x.replacements.map((r: any) => <div key={r.cusip}><span className="mono">{r.cusip}</span> {r.description} <span className="muted">({r.reasons.join(", ")})</span></div>)
                : <span className="muted">{x.selected ? x.note ?? "—" : ""}</span>}</td>
            </tr>
          ))}</tbody>
        </table>
        <div className="body muted">Replacements exclude anything the identity policy blocks or warns on, and prefer the fund's own state for munis. A sale is only recommended when the engine finds no wash sale against history or planned buys.</div>
      </div>
    </>
  );
}

/** A different lot method only when it saves at least $1 of estimated tax over the method used. */
function better(r: any): { method: string; saves: number } | null {
  const used = r.methods.find((m: any) => m.method === r.lot_method_used && !m.errors.length);
  const best = r.methods.find((m: any) => m.method === r.recommended_method && !m.errors.length);
  if (!used || !best || best.method === used.method) return null;
  const saves = used.estimated_tax - best.estimated_tax;
  return saves >= 1 ? { method: best.method, saves } : null;
}
