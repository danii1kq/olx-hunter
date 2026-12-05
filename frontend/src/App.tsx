import { useCallback, useEffect, useMemo, useState } from "react"
import { ArrowDownUp, ArrowRight, Bookmark, CheckCircle2, ChevronDown, CircleAlert, Clock3, Download, Grid2X2, LayoutDashboard, List, LoaderCircle, Moon, Plus, Search, Settings2, SlidersHorizontal, Sparkles, Sun } from "lucide-react"
import { Button } from "./components/ui/button"
import { ListingCards, ListingDetail, ListingTable } from "./components/Listings"
import { Settings } from "./components/Settings"
import type { Bootstrap, Config, Job, Listing, Run } from "./types"

type Page = "listings" | "favorites" | "history"
type Filter = "all" | "interesting" | "clarify"
const activePhases = new Set(["starting", "searching", "analyzing"])

async function request<T>(path: string, token: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(path, { ...options, headers: { ...(options.body ? { "Content-Type": "application/json" } : {}), ...(options.method && options.method !== "GET" ? { "X-Local-Token": token } : {}), ...options.headers } })
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    throw new Error(typeof data.detail === "string" ? data.detail : "Не удалось выполнить запрос")
  }
  return response.json() as Promise<T>
}

function phaseLabel(phase: string) {
  return ({ starting: "Запускаем поиск", searching: "Ищем объявления", analyzing: "Анализируем объявления", completed: "Поиск завершён", partial: "Поиск завершён частично", failed: "Ошибка поиска", interrupted: "Поиск прерван", running: "Идёт поиск", idle: "Готов к поиску" } as Record<string, string>)[phase] ?? "Готов к поиску"
}

function App() {
  const [boot, setBoot] = useState<Bootstrap | null>(null)
  const [items, setItems] = useState<Listing[]>([])
  const [runs, setRuns] = useState<Run[]>([])
  const [job, setJob] = useState<Job>({ phase: "idle", run_id: null, processed: 0, error: null })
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

  const refresh = useCallback(async () => {
    if (!boot) return
    const suffix = selectedRun === null ? "" : `?run_id=${selectedRun}`
    const [listings, history, current] = await Promise.all([
      request<Listing[]>(`/api/listings${suffix}`, boot.token), request<Run[]>("/api/runs", boot.token), request<Job>("/api/scans/current", boot.token),
    ])
    setItems(listings); setRuns(history); setJob(current)
  }, [boot, selectedRun])

  useEffect(() => {
    if (!boot) return
    refresh().catch(() => setError("Не удалось загрузить объявления."))
  }, [boot, refresh])

  useEffect(() => {
    if (!activePhases.has(job.phase)) return
    const timer = window.setInterval(() => { refresh().catch(() => setError("Не удалось обновить состояние поиска.")) }, 2000)
    return () => window.clearInterval(timer)
  }, [job.phase, refresh])

  async function saveSettings(config: Config, key: string) {
    if (!boot) return
    await request("/api/settings", boot.token, { method: "PUT", body: JSON.stringify({ config, api_key: key || null }) })
    setBoot({ ...boot, config, has_key: true, setup_completed: true })
    setSettingsOpen(false)
  }

  async function startScan(retryFailed = false) {
    if (!boot) return
    setError("")
    setSelectedRun(null)
    try {
      await request("/api/scans", boot.token, { method: "POST", body: JSON.stringify({ limit: 20, retry_failed: retryFailed }) })
      setJob({ phase: "starting", run_id: null, processed: 0, error: null })
      setPage("listings")
    } catch (err) { setError(err instanceof Error ? err.message : "Не удалось запустить поиск") }
  }

  async function toggleFavorite(item: Listing) {
    if (!boot) return
    try {
      await request(`/api/listings/${item.id}/favorite`, boot.token, { method: "PUT", body: JSON.stringify({ favorite: !item.favorite }) })
      setItems((current) => current.map((entry) => entry.id === item.id ? { ...entry, favorite: !item.favorite } : entry))
      setSelected((current) => current?.id === item.id ? { ...current, favorite: !item.favorite } : current)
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

  const running = activePhases.has(job.phase)
  const interested = items.filter((item) => item.included).length
  const favorites = items.filter((item) => item.favorite).length
  const settingsRequired = !!boot && !boot.setup_completed

  return <div className="app-shell">
    <aside className="sidebar">
      <div className="brand"><span className="brand-mark"><Search size={21} strokeWidth={2.5} /></span><div><strong>olx hunter<span>.</span></strong><small>ЛИЧНЫЙ ПОМОЩНИК</small></div></div>
      <div className="sidebar-label">РАБОЧЕЕ ПРОСТРАНСТВО</div>
      <nav aria-label="Основная навигация" className="sidebar-nav">
        <button className={page === "listings" ? "nav-active" : ""} onClick={() => { setPage("listings"); setSelectedRun(null) }}><LayoutDashboard size={18} />Объявления</button>
        <button className={page === "favorites" ? "nav-active" : ""} onClick={() => { setPage("favorites"); setSelectedRun(null) }}><Bookmark size={18} />Избранное {favorites > 0 && <span className="nav-count">{favorites}</span>}</button>
        <button className={page === "history" ? "nav-active" : ""} onClick={() => setPage("history")}><Clock3 size={18} />История</button>
      </nav>
      <div className="sidebar-bottom"><div className="sidebar-note"><div className="sidebar-note-icon"><Sparkles size={16} /></div><strong>Меньше поиска.<br />Больше находок.</strong><p>Все подходящие объявления в одном месте.</p></div><button className="settings-nav" onClick={() => setSettingsOpen(true)}><Settings2 size={18} />Настройки <ArrowRight size={15} /></button></div>
    </aside>
    <main className="main-content">
      <header className="topbar"><div className="breadcrumb">Рабочее пространство <span>/</span> <strong>{page === "history" ? "История" : page === "favorites" ? "Избранное" : "Объявления"}</strong></div><div className="topbar-right"><span className="local-status"><span /> Локальный режим</span><button className="theme-toggle" aria-label={theme === "dark" ? "Включить светлую тему" : "Включить тёмную тему"} title={theme === "dark" ? "Светлая тема" : "Тёмная тема"} onClick={() => setTheme(theme === "dark" ? "light" : "dark")}>{theme === "dark" ? <Sun size={17} /> : <Moon size={17} />}</button><Button variant="outline" size="small" onClick={() => setSettingsOpen(true)}><SlidersHorizontal size={15} /> Настроить</Button></div></header>
      <div className="content-wrap">
        {error && <div className="notice notice-error" role="alert"><CircleAlert size={17} />{error}<button onClick={() => setError("")} aria-label="Закрыть">×</button></div>}
        {job.error && !running && <div className="notice notice-error"><CircleAlert size={17} />{job.error}{job.phase === "partial" && <Button variant="outline" size="small" onClick={() => startScan(true)}>Повторить</Button>}</div>}
        {page === "history" ? <><div className="page-heading"><div><div className="eyebrow">ВАША АКТИВНОСТЬ</div><h1>История поисков</h1><p>Результаты предыдущих запусков всегда под рукой.</p></div></div><div className="history-list">{runs.length === 0 ? <div className="empty-state"><Clock3 size={28} /><h3>История пока пуста</h3><p>Здесь появятся ваши запуски поиска.</p></div> : runs.map((run) => <div className="history-row" key={run.id}><div className="history-icon"><Clock3 size={18} /></div><div className="history-text"><strong>Поиск #{run.id}</strong><span>{new Date(run.started_at).toLocaleString("ru-RU")}</span></div><span className="history-status">{phaseLabel(run.status)}</span><Button variant="ghost" size="small" onClick={() => { setSelectedRun(run.id); setPage("listings"); setFilter("all") }}>Посмотреть <ArrowRight size={15} /></Button><Button asChild variant="ghost" size="icon"><a href={`/api/runs/${run.id}/export`} aria-label="Скачать CSV"><Download size={17} /></a></Button></div>)}</div></> : <>
          <div className="page-heading"><div><div className="eyebrow">ВАШ ПЕРСОНАЛЬНЫЙ ПОИСК</div><h1>{page === "favorites" ? "Избранное" : selectedRun ? `Поиск #${selectedRun}` : "Хорошие находки"}<span className="heading-dot">.</span></h1><p>{page === "favorites" ? "Объявления, которые вы сохранили для себя." : "Объявления, которые заслуживают вашего внимания."}</p></div><Button onClick={() => startScan()} disabled={running || !boot?.setup_completed}>{running ? <LoaderCircle size={17} className="spin" /> : <Plus size={17} />}{running ? "Идёт поиск" : "Найти объявления"}</Button></div>
          <div className="search-overview"><div className="overview-main"><div className="overview-icon"><Search size={20} /></div><div><div className="overview-label">ВАШ ЗАПРОС</div><strong>{boot?.config?.query || "Поиск ещё не настроен"}</strong><span>{boot?.config ? `${boot.config.city} · до ${new Intl.NumberFormat("ru-RU").format(boot.config.max_price_kzt)} ₸` : "Добавьте критерии, чтобы начать"}</span></div></div><div className="overview-divider" /><div className="overview-stat"><span>НАЙДЕНО</span><strong>{items.length}</strong></div><div className="overview-stat"><span>СТОИТ ПРОВЕРИТЬ</span><strong>{interested}</strong></div><div className="overview-action"><Button variant="ghost" size="small" onClick={() => setSettingsOpen(true)}>Изменить <ArrowRight size={15} /></Button></div></div>
          {(running || job.phase !== "idle") && <div className={`job-line ${running ? "job-running" : ""}`} role="status">{running ? <LoaderCircle size={15} className="spin" /> : job.phase === "completed" ? <CheckCircle2 size={15} /> : <CircleAlert size={15} />}<span>{phaseLabel(job.phase)}</span>{job.processed > 0 && <span className="job-count">Обработано {job.processed}</span>}</div>}
          <div className="section-heading"><div><h2>{page === "favorites" ? "Сохранённые объявления" : "Результаты поиска"}</h2><p>{visible.length} {visible.length === 1 ? "объявление" : "объявлений"}</p></div></div>
          <div className="toolbar"><div className="filter-tabs" aria-label="Фильтр объявлений">{([ ["all", "Все"], ["interesting", "Подходят"], ["clarify", "Уточнить"] ] as const).map(([value, label]) => <button key={value} className={filter === value ? "filter-active" : ""} aria-pressed={filter === value} onClick={() => setFilter(value)}>{label}</button>)}</div><div className="toolbar-right"><label className="search-field"><Search size={16} /><span className="sr-only">Поиск по результатам</span><input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Найти в результатах" /></label><label className="sort-field"><ArrowDownUp size={15} /><span className="sr-only">Сортировка</span><select value={sort} onChange={(e) => setSort(e.target.value)}><option value="score">По оценке</option><option value="price">По цене</option><option value="recent">Сначала новые</option></select><ChevronDown size={14} /></label><div className="view-toggle" aria-label="Вид результатов"><button aria-label="Карточки" aria-pressed={view === "cards"} className={view === "cards" ? "view-active" : ""} onClick={() => setView("cards")}><Grid2X2 size={16} /></button><button aria-label="Таблица" aria-pressed={view === "table"} className={view === "table" ? "view-active" : ""} onClick={() => setView("table")}><List size={17} /></button></div></div></div>
          {visible.length ? view === "cards" ? <ListingCards items={visible} select={setSelected} toggle={toggleFavorite} /> : <ListingTable items={visible} select={setSelected} toggle={toggleFavorite} /> : <div className="empty-state"><div className="empty-icon"><Search size={23} /></div><h3>{running ? "Ищем подходящие объявления" : page === "favorites" ? "Здесь будет ваше избранное" : items.length ? "Ничего не подошло под фильтры" : "Начните с первого поиска"}</h3><p>{running ? "Результаты появятся здесь по мере обработки." : page === "favorites" ? "Сохраняйте объявления, чтобы вернуться к ним позже." : items.length ? "Попробуйте изменить фильтры или поисковый запрос." : "Настройте критерии и запустите поиск объявлений."}</p></div>}
        </>}
        <div className="page-foot"><Sparkles size={14} /> Оценка помогает выбрать объявление для проверки. Решение остаётся за вами.</div>
      </div>
    </main>
    {boot && settingsOpen && <Settings key={`${boot.setup_completed}-${settingsOpen}`} open={settingsOpen} required={settingsRequired} config={boot.config} hasKey={boot.has_key} onClose={() => setSettingsOpen(false)} onSave={saveSettings} />}
    <ListingDetail item={selected} close={() => setSelected(null)} toggle={toggleFavorite} />
  </div>
}

export default App
