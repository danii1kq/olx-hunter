import * as Dialog from "@radix-ui/react-dialog"
import { useEffect, useState } from "react"
import { ArrowUpRight, Bookmark, CalendarDays, ImageOff, MapPin, Sparkles, X } from "lucide-react"
import { Button } from "./ui/button"
import type { Listing } from "../types"

export function price(value: number | null) {
  return value === null ? "Цена не указана" : `${new Intl.NumberFormat("ru-RU").format(value)} ₸`
}

function verdict(value?: string) {
  if (value === "inspect") return "Стоит проверить"
  if (value === "clarify") return "Нужно уточнить"
  if (value === "skip") return "Есть риски"
  return "Ожидает оценки"
}

function assessmentStatus(item: Listing) {
  if (item.analysis) return verdict(item.analysis.verdict)
  const labels: Record<string, string> = {
    analysis_pending: "В очереди на анализ",
    retry_requires_confirmation: "Нужен явный повтор",
    retry_limit: "Попытки исчерпаны",
    detail_unavailable: "Детали недоступны",
    unknown_price: "Цена неизвестна",
    unknown_city: "Город неизвестен",
    unknown_date: "Дата неизвестна",
    price_above_limit: "Дороже бюджета",
    wrong_city: "Другой город",
    outside_age_window: "За пределами периода",
    ai_error: "Ошибка анализа",
    ai_not_available: "Анализ недоступен",
    ai_limit: "Лимит анализа",
    not_analyzed: "Без оценки",
  }
  return item.reason ? labels[item.reason] || "Без оценки" : "Без оценки"
}

function date(value: string | null) {
  if (!value) return "Дата не указана"
  const parsed = new Date(value)
  return Number.isNaN(parsed.valueOf()) ? "Дата не указана" : new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short" }).format(parsed)
}

function safeOlxLink(value: string): string | null {
  try {
    const url = new URL(value)
    return url.protocol === "https:" && ["olx.kz", "www.olx.kz"].includes(url.hostname) && !url.username && !url.password && !url.port ? url.href : null
  } catch {
    return null
  }
}

function Picture({ item }: { item: Listing }) {
  const [failed, setFailed] = useState(false)
  useEffect(() => setFailed(false), [item.listing.image_url])
  return <div className="listing-image">{item.listing.image_url && !failed
    ? <img src={item.listing.image_url} alt="" loading="lazy" referrerPolicy="no-referrer" onError={() => setFailed(true)} />
    : <div className="image-placeholder"><ImageOff size={23} /><span>Нет фото</span></div>}</div>
}

function Score({ item }: { item: Listing }) {
  return item.analysis ? <span className="score"><Sparkles size={13} /> {item.analysis.score}<small>/ 10</small></span> : <span className="score score-empty">Без оценки</span>
}

export function ListingCards({ items, select, toggle }: { items: Listing[]; select: (item: Listing) => void; toggle: (item: Listing) => void }) {
  return <div className="cards-grid">{items.map((item) => <article className="listing-card" key={item.id}>
    <button className="image-button" onClick={() => select(item)} aria-label={`Подробнее: ${item.listing.title}`}><Picture item={item} /></button>
    <button className={`save-button ${item.favorite ? "saved" : ""}`} onClick={() => toggle(item)} aria-label={item.favorite ? "Убрать из избранного" : "В избранное"} aria-pressed={item.favorite}><Bookmark size={17} fill={item.favorite ? "currentColor" : "none"} /></button>
    <div className="card-content">
      <div className="card-top"><Score item={item} /><span className="date-label">{date(item.listing.published_at)}</span></div>
      <button className="listing-title" onClick={() => select(item)}>{item.listing.title}</button>
      <div className="listing-price">{price(item.listing.price_kzt)}</div>
      <p className="listing-summary">{item.analysis?.summary || assessmentStatus(item)}</p>
      <div className="card-footer"><span><MapPin size={14} />{item.listing.city || "Город не указан"}</span><button onClick={() => select(item)} aria-label={`Открыть: ${item.listing.title}`}><ArrowUpRight size={17} /></button></div>
    </div>
  </article>)}</div>
}

export function ListingTable({ items, select, toggle }: { items: Listing[]; select: (item: Listing) => void; toggle: (item: Listing) => void }) {
  return <div className="table-container"><table><thead><tr><th>Объявление</th><th>Цена</th><th>Оценка</th><th>Вердикт</th><th>Город</th><th><span className="sr-only">Избранное</span></th></tr></thead><tbody>
    {items.map((item) => <tr key={item.id}><td><button className="table-title" onClick={() => select(item)}>{item.listing.title}</button><div className="table-date">{date(item.listing.published_at)}</div></td><td className="table-price">{price(item.listing.price_kzt)}</td><td><Score item={item} /></td><td>{assessmentStatus(item)}</td><td>{item.listing.city || "-"}</td><td><Button variant="ghost" size="icon" onClick={() => toggle(item)} aria-label={item.favorite ? "Убрать из избранного" : "В избранное"} aria-pressed={item.favorite}><Bookmark size={17} fill={item.favorite ? "currentColor" : "none"} /></Button></td></tr>)}
  </tbody></table></div>
}

export function ListingDetail({ item, close, toggle }: { item: Listing | null; close: () => void; toggle: (item: Listing) => void }) {
  return <Dialog.Root open={!!item} onOpenChange={(open) => { if (!open) close() }}><Dialog.Portal><Dialog.Overlay className="dialog-overlay" /><Dialog.Content className="detail-dialog">
    {item && <><div className="detail-top"><Dialog.Title>Об объявлении</Dialog.Title><Dialog.Close asChild><Button variant="ghost" size="icon" aria-label="Закрыть"><X size={19} /></Button></Dialog.Close></div><Dialog.Description className="sr-only">Подробности и оценка объявления</Dialog.Description>
      <Picture item={item} /><div className="detail-body"><div className="detail-score"><Score item={item} /><span>{assessmentStatus(item)}</span></div><h2>{item.listing.title}</h2><div className="detail-price">{price(item.listing.price_kzt)}</div><div className="detail-meta"><span><MapPin size={15} />{item.listing.city || "Город не указан"}</span><span><CalendarDays size={15} />{date(item.listing.published_at)}</span></div>
        {item.analysis ? <><div className="detail-section"><h3>Кратко</h3><p>{item.analysis.summary}</p></div><div className="detail-section"><h3>Плюсы</h3>{item.analysis.pros.length ? <ul>{item.analysis.pros.map((line, i) => <li key={i}>{line}</li>)}</ul> : <p>Не указаны</p>}</div><div className="detail-section"><h3>На что обратить внимание</h3>{item.analysis.risks.length ? <ul>{item.analysis.risks.map((line, i) => <li key={i}>{line}</li>)}</ul> : <p>Явных рисков не указано</p>}</div></> : <div className="detail-section"><p>Оценка недоступна для этого объявления.</p></div>}
        <div className="detail-actions">{safeOlxLink(item.listing.url) && <Button asChild><a href={safeOlxLink(item.listing.url)!} target="_blank" rel="noopener noreferrer">Открыть на OLX <ArrowUpRight size={16} /></a></Button>}<Button variant="outline" onClick={() => toggle(item)}><Bookmark size={16} fill={item.favorite ? "currentColor" : "none"} />{item.favorite ? "В избранном" : "Сохранить"}</Button></div>
      </div></>}
  </Dialog.Content></Dialog.Portal></Dialog.Root>
}
