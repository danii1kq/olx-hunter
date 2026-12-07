import { useEffect, useMemo, useState } from "react"
import { ArrowDownUp, ArrowRight, Bookmark, CheckCircle2, ChevronDown, CircleAlert, Clock3, Download, Grid2X2, LayoutDashboard, List, LoaderCircle, Moon, Plus, Radar, Search, Settings2, SlidersHorizontal, Sparkles, Square, Sun } from "lucide-react"
import { Button } from "./components/ui/button"
import { ListingCards, ListingDetail, ListingTable } from "./components/Listings"
import { Settings } from "./components/Settings"
import type { Bootstrap, Config, Job, Listing, Run } from "./types"

type Page = "listings" | "favorites" | "history"
type Filter = "all" | "interesting" | "clarify"
const activePhases = new Set(["starting", "searching", "analyzing", "watching"])
const idleJob: Job = { phase: "idle", run_id: null, run: null, processed: 0, error: null, watch: false }

async function request<T>(path: string, token: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(path, { ...options, headers: { ...(options.body ? { "Content-Type": "application/json" } : {}), ...(options.method && options.method !== "GET" ? { "X-Local-Token": token } : {}), ...options.headers } })
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    throw new Error(typeof data.detail === "string" ? data.detail : "Не удалось выполнить запрос")
  }
  return response.json() as Promise<T>
}

function phaseLabel(phase: string) {
  return ({ starting: "Запускаем поиск", searching: "Ищем объявления", analyzing: "Анализируем объявления", watching: "Следим за новыми объявлениями", completed: "Поиск завершён", partial: "Поиск завершён частично", failed: "Ошибка поиска", interrupted: "Поиск прерван", running: "Идёт поиск", idle: "Готов к поиску" } as Record<string, string>)[phase] ?? "Готов к поиску"
}

function App() {
  const [boot, setBoot] = useState<Bootstrap | null>(null)
  const [results, setResults] = useState<{ path: string; items: Listing[] } | null>(null)
  const [runs, setRuns] = useState<Run[]>([])
  const [job, setJob] = useState<Job>(idleJob)
  const [page, setPage] = useState<Page>("listings")
  const [filter, setFilter] = useState<Filter>("all")
  const [view, setView] = useState<"cards" | "table">("cards")
  const [sort, setSort] = useState("score")
  const [search, setSearch] = useState("")
  const [selected, setSelected] = useState<Listing | null>(null)
  const [selectedRun, setSelectedRun] = useState<number | null>(null)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [error, setError] = useState("")
  const [theme, setTheme] = useState<"light" | "dark">(() => {
    const saved = localStorage.getItem("olx-hunter-theme")
    if (saved === "light" || saved === "dark") return saved
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"
  })

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    localStorage.setItem("olx-hunter-theme", theme)
  }, [theme])

  useEffect(() => {
    request<Bootstrap>("/api/bootstrap", "").then((value) => { setBoot(value); setSettingsOpen(!value.setup_completed) }).catch(() => setError("Не удалось подключиться к локальному сервису."))
  }, [])

  const token = boot?.token
  const running = activePhases.has(job.phase)
  const watching = !!job.watch
  const latestRun = (job.run?.id ?? 0) >= (runs[0]?.id ?? 0) ? job.run : runs[0]
  const viewingRun = selectedRun === null
    ? latestRun
    : job.run?.id === selectedRun ? job.run : runs.find((run) => run.id === selectedRun)
  const viewingActiveRun = running && (selectedRun === null
    ? job.run_id === null || job.run_id === latestRun?.id
    : selectedRun === job.run_id)
  const listPath = page === "favorites" ? "/api/listings?favorites=true"
    : page === "history" || viewingActiveRun || !viewingRun ? null
      : `/api/listings?run_id=${viewingRun.id}${selectedRun === null ? "&included=true" : ""}`
  const items = results?.path === listPath ? results.items : []
  const historyPhase = running ? "active" : job.phase

  useEffect(() => {
    if (!token) return
    const controller = new AbortController()
    let timer: number | undefined
    async function check() {
      try {
        const current = await request<Job>("/api/scans/current", "", { signal: controller.signal })
        if (!controller.signal.aborted) {
          setJob(current)
          if (activePhases.has(current.phase)) timer = window.setTimeout(check, 2000)
        }
      } catch {
        if (!controller.signal.aborted) {
          setError("Не удалось обновить состояние поиска.")
          if (running) timer = window.setTimeout(check, 2000)
        }
      }
    }
    void check()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [token, running])

  useEffect(() => {
    if (!token) return
    const controller = new AbortController()
    request<Run[]>("/api/runs", "", { signal: controller.signal })
      .then((value) => { if (!controller.signal.aborted) setRuns(value) })
      .catch(() => { if (!controller.signal.aborted) setError("Не удалось загрузить историю.") })
    return () => controller.abort()
  }, [token, historyPhase, job.run_id])

  useEffect(() => {
    if (!token || !listPath) return
    const controller = new AbortController()
    request<Listing[]>(listPath, "", { signal: controller.signal })
      .then((value) => { if (!controller.signal.aborted) setResults({ path: listPath, items: value }) })
      .catch(() => { if (!controller.signal.aborted) setError("Не удалось загрузить объявления.") })
    return () => controller.abort()
  }, [token, listPath, historyPhase])

  async function saveSettings(config: Config, key: string) {
    if (!boot) return
    await request("/api/settings", boot.token, { method: "PUT", body: JSON.stringify({ config, api_key: key || null }) })
    setBoot({ ...boot, config, has_key: true, setup_completed: true })
    setSettingsOpen(false)
  }

  async function startScan() {
    if (!boot) return
    setError("")
    setSelectedRun(null)
    setFilter("all")
    try {
      await request("/api/scans", boot.token, { method: "POST", body: "{}" })
      setJob({ ...idleJob, phase: "starting" })
      setPage("listings")
    } catch (err) { setError(err instanceof Error ? err.message : "Не удалось запустить поиск") }
  }

  async function startWatch() {
    if (!boot) return
    setError("")
    setSelectedRun(null)
    setFilter("all")
    try {
      await request("/api/watch", boot.token, { method: "POST", body: "{}" })
      setJob({ ...idleJob, phase: "starting", watch: true })
      setPage("listings")
    } catch (err) { setError(err instanceof Error ? err.message : "Не удалось запустить фоновый поиск") }
  }

  async function stopWatch() {
    if (!boot) return
    try {
      await request("/api/watch/stop", boot.token, { method: "POST" })
    } catch (err) { setError(err instanceof Error ? err.message : "Не удалось остановить фоновый поиск") }
  }

  async function continueAnalysis(run: Run, retryFailed: boolean) {
    if (!boot) return
    setError("")
    try {
      await request(`/api/runs/${run.id}/resume-analysis`, boot.token, {
        method: "POST", body: JSON.stringify({ retry_failed: retryFailed }),
      })
      setJob({ ...idleJob, phase: "analyzing", run_id: run.id, run })
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось продолжить анализ")
    }
  }

  async function toggleFavorite(item: Listing) {
    if (!boot) return
    try {
      const saved = await request<{ ids: number[]; favorite: boolean }>(`/api/listings/${item.id}/favorite`, boot.token, {
        method: "PUT", body: JSON.stringify({ favorite: !item.favorite }),
      })
      const ids = new Set(saved.ids)
      setResults((current) => current && ({
        ...current, items: current.items.map((entry) => ids.has(entry.id) ? { ...entry, favorite: saved.favorite } : entry),
      }))
      setSelected((current) => current && ids.has(current.id) ? { ...current, favorite: saved.favorite } : current)
    } catch { setError("Не удалось обновить избранное.") }
  }

  const visible = useMemo(() => {
    const selectedItems = items.filter((item) => {
      if (page === "favorites" && !item.favorite) return false
      if (filter === "interesting" && !item.included) return false
      if (filter === "clarify" && item.analysis?.verdict !== "clarify") return false
      return item.listing.title.toLocaleLowerCase("ru").includes(search.toLocaleLowerCase("ru"))
    })
    return [...selectedItems].sort((a, b) => sort === "price" ? (a.listing.price_kzt ?? Infinity) - (b.listing.price_kzt ?? Infinity) : sort === "recent" ? (b.listing.published_at ?? "").localeCompare(a.listing.published_at ?? "") : (b.analysis?.score ?? 0) - (a.analysis?.score ?? 0))
  }, [items, page, filter, search, sort])

  const profile = viewingRun?.profile ?? boot?.config
  const canContinue = !running && !!viewingRun?.pending
  const settingsRequired = !!boot && !boot.setup_completed

  return <div className="app-shell">
    <aside className="sidebar">
      <div className="brand"><span className="brand-mark"><Search size={21} strokeWidth={2.5} /></span><div><strong>olx hunter<span>.</span></strong><small>ЛИЧНЫЙ ПОМОЩНИК</small></div></div>
      <div className="sidebar-label">РАБОЧЕЕ ПРОСТРАНСТВО</div>
      <nav aria-label="Основная навигация" className="sidebar-nav">
        <button className={page === "listings" ? "nav-active" : ""} onClick={() => {
          setPage("listings"); setSelectedRun(null); setFilter("all")
        }}><LayoutDashboard size={18} />Объявления</button>
        <button className={page === "favorites" ? "nav-active" : ""} onClick={() => { setPage("favorites"); setSelectedRun(null); setFilter("all") }}><Bookmark size={18} />Избранное</button>
        <button className={page === "history" ? "nav-active" : ""} onClick={() => setPage("history")}><Clock3 size={18} />История</button>
      </nav>
      <div className="sidebar-bottom"><div className="sidebar-note"><div className="sidebar-note-icon"><Sparkles size={16} /></div><strong>Меньше поиска.<br />Больше находок.</strong><p>Все подходящие объявления в одном месте.</p></div><button className="settings-nav" onClick={() => setSettingsOpen(true)}><Settings2 size={18} />Настройки <ArrowRight size={15} /></button></div>
    </aside>
    <main className="main-content">
      <header className="topbar"><div className="breadcrumb">Рабочее пространство <span>/</span> <strong>{page === "history" ? "История" : page === "favorites" ? "Избранное" : "Объявления"}</strong></div><div className="topbar-right"><span className="local-status"><span /> Локальный режим</span><button className="theme-toggle" aria-label={theme === "dark" ? "Включить светлую тему" : "Включить тёмную тему"} title={theme === "dark" ? "Светлая тема" : "Тёмная тема"} onClick={() => setTheme(theme === "dark" ? "light" : "dark")}>{theme === "dark" ? <Sun size={17} /> : <Moon size={17} />}</button><Button variant="outline" size="small" onClick={() => setSettingsOpen(true)}><SlidersHorizontal size={15} /> Настроить</Button></div></header>
      <div className="content-wrap">
        {error && <div className="notice notice-error" role="alert"><CircleAlert size={17} />{error}<button onClick={() => setError("")} aria-label="Закрыть">×</button></div>}
        {job.error && !running && <div className="notice notice-error"><CircleAlert size={17} />{job.error}</div>}
        {page === "history" ? <><div className="page-heading"><div><div className="eyebrow">ВАША АКТИВНОСТЬ</div><h1>История поисков</h1><p>Результаты предыдущих запусков всегда под рукой.</p></div></div><div className="history-list">{runs.length === 0 ? <div className="empty-state"><Clock3 size={28} /><h3>История пока пуста</h3><p>Здесь появятся ваши запуски поиска.</p></div> : runs.map((run) => <div className="history-row" key={run.id}><div className="history-icon"><Clock3 size={18} /></div><div className="history-text"><strong>Поиск #{run.id}</strong><span>{new Date(run.started_at).toLocaleString("ru-RU")}</span></div><span className="history-status">{phaseLabel(run.status)}</span><Button variant="ghost" size="small" onClick={() => { setSelectedRun(run.id); setPage("listings"); setFilter("all") }}>Посмотреть <ArrowRight size={15} /></Button><Button asChild variant="ghost" size="icon"><a href={`/api/runs/${run.id}/export`} aria-label="Скачать CSV"><Download size={17} /></a></Button></div>)}</div></> : <>
          <div className="page-heading"><div><div className="eyebrow">ВАШ ПЕРСОНАЛЬНЫЙ ПОИСК</div><h1>{page === "favorites" ? "Избранное" : selectedRun ? `Поиск #${selectedRun}` : "Хорошие находки"}<span className="heading-dot">.</span></h1><p>{page === "favorites" ? "Объявления, которые вы сохранили для себя." : "Объявления, которые заслуживают вашего внимания."}</p></div><div className="heading-actions"><Button variant="outline" onClick={() => watching ? stopWatch() : startWatch()} disabled={!watching && (running || !boot?.setup_completed)}>{watching ? <Square size={15} /> : <Radar size={17} />}{watching ? "Остановить" : "Следить"}</Button><Button onClick={() => startScan()} disabled={running || !boot?.setup_completed}>{running ? <LoaderCircle size={17} className="spin" /> : <Plus size={17} />}{running ? "Идёт поиск" : "Найти объявления"}</Button></div></div>
          {page === "listings" && <div className="search-overview">
            <div className="overview-main"><div className="overview-icon"><Search size={20} /></div><div>
              <div className="overview-label">ЗАПРОС</div>
              <strong>{profile?.query || "Поиск ещё не настроен"}</strong>
              <span>{profile?.city && profile.max_price_kzt ? `${profile.city} · до ${new Intl.NumberFormat("ru-RU").format(profile.max_price_kzt)} ₸` : "Укажите критерии поиска"}</span>
            </div></div>
            <div className="overview-divider" />
            <div className="overview-stat"><span>СОХРАНЕНО</span><strong>{viewingRun?.saved ?? 0}</strong></div>
            <div className="overview-stat"><span>ОЦЕНЕНО</span><strong>{viewingRun?.analyzed ?? 0}</strong></div>
            <div className="overview-stat"><span>СТОИТ ПРОВЕРИТЬ</span><strong>{viewingRun?.included ?? 0}</strong></div>
            <div className="overview-action"><Button variant="ghost" size="small" onClick={() => setSettingsOpen(true)}>Настройки <ArrowRight size={15} /></Button></div>
          </div>}
          {page === "listings" && viewingActiveRun && <div className="job-line job-running" role="status">
            <LoaderCircle size={15} className="spin" />
            <span>{phaseLabel(job.phase)}</span>
            {viewingRun && <span className="job-count">В очереди {viewingRun.pending}</span>}
          </div>}
          {page === "listings" && viewingRun && !viewingActiveRun && <div className="job-line" role="status">
            {viewingRun.status === "completed" ? <CheckCircle2 size={15} /> : <CircleAlert size={15} />}
            <span>{phaseLabel(viewingRun.status)}</span>
            {viewingRun.pending > 0 && <span className="job-count">В очереди {viewingRun.pending}</span>}
            {!viewingRun.collection_finished && !viewingRun.collection_error && <span className="job-count">Выдача просмотрена частично</span>}
          </div>}
          {page === "listings" && viewingRun && !viewingActiveRun && <>
            {viewingRun.collection_error && <div className="notice notice-error mt-3"><CircleAlert size={17} />{viewingRun.collection_error}</div>}
            {viewingRun.analysis_error && <div className="notice notice-error mt-3"><CircleAlert size={17} />{viewingRun.analysis_error}</div>}
            {viewingRun.analysis_retry_at && Date.parse(viewingRun.analysis_retry_at) > Date.now() &&
              <p className="job-line">Продолжение доступно после {new Date(viewingRun.analysis_retry_at).toLocaleString("ru-RU")}.</p>}
            {canContinue && <div className="flex flex-wrap gap-2 mt-3">
              {viewingRun.pending > viewingRun.needs_retry && <Button size="small" onClick={() => continueAnalysis(viewingRun, false)}>Продолжить анализ</Button>}
              {viewingRun.needs_retry > 0 && <Button variant="outline" size="small" onClick={() => continueAnalysis(viewingRun, true)}>Повторить неудачные оценки</Button>}
            </div>}
          </>}
          <div className="section-heading"><div>
            <h2>{page === "favorites" ? "Сохранённые объявления" : selectedRun === null ? "Подборка" : "Карточки запуска"}</h2>
            <p>Объявлений: {visible.length}</p>
          </div>
          {page === "listings" && selectedRun === null && viewingRun && !viewingActiveRun &&
            <Button variant="outline" size="small" onClick={() => { setSelectedRun(viewingRun.id); setFilter("all") }}>Все сохранённые</Button>}
          </div>
          <div className="toolbar">{(page === "favorites" || selectedRun !== null) && <div className="filter-tabs" aria-label="Фильтр объявлений">{([ ["all", "Все"], ["interesting", "Подходят"], ["clarify", "Уточнить"] ] as const).map(([value, label]) => <button key={value} className={filter === value ? "filter-active" : ""} aria-pressed={filter === value} onClick={() => setFilter(value)}>{label}</button>)}</div>}<div className="toolbar-right"><label className="search-field"><Search size={16} /><span className="sr-only">Поиск по результатам</span><input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Найти в результатах" /></label><label className="sort-field"><ArrowDownUp size={15} /><span className="sr-only">Сортировка</span><select value={sort} onChange={(e) => setSort(e.target.value)}><option value="score">По оценке</option><option value="price">По цене</option><option value="recent">Сначала новые</option></select><ChevronDown size={14} /></label><div className="view-toggle" aria-label="Вид результатов"><button aria-label="Карточки" aria-pressed={view === "cards"} className={view === "cards" ? "view-active" : ""} onClick={() => setView("cards")}><Grid2X2 size={16} /></button><button aria-label="Таблица" aria-pressed={view === "table"} className={view === "table" ? "view-active" : ""} onClick={() => setView("table")}><List size={17} /></button></div></div></div>
          {visible.length ? view === "cards" ? <ListingCards items={visible} select={setSelected} toggle={toggleFavorite} />
            : <ListingTable items={visible} select={setSelected} toggle={toggleFavorite} />
            : <div className="empty-state">
              <div className="empty-icon"><Search size={23} /></div>
              <h3>{viewingActiveRun && page === "listings" ? "Поиск и анализ выполняются"
                : page === "favorites" ? "Объявлений в избранном пока нет"
                  : !viewingRun ? "Начните с поиска"
                    : items.length ? "Объявления не прошли фильтры"
                      : viewingRun.saved ? "Подходящих оценок пока нет" : "В этом запуске объявлений нет"}</h3>
              {viewingActiveRun && page === "listings" && <p>Подборка появится после завершения или паузы.</p>}
            </div>}
        </>}
        <div className="page-foot"><Sparkles size={14} /> Оценка помогает выбрать объявление для проверки. Решение остаётся за вами.</div>
      </div>
    </main>
    {boot && settingsOpen && <Settings key={`${boot.setup_completed}-${settingsOpen}`} open={settingsOpen} required={settingsRequired} config={boot.config} hasKey={boot.has_key} onClose={() => setSettingsOpen(false)} onSave={saveSettings} />}
    <ListingDetail item={selected} close={() => setSelected(null)} toggle={toggleFavorite} />
  </div>
}

export default App
