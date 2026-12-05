import { useState, type FormEvent } from "react"
import * as Dialog from "@radix-ui/react-dialog"
import { ArrowRight, Check, LockKeyhole, SlidersHorizontal, X } from "lucide-react"
import { Button } from "./ui/button"
import { defaultConfig, type Config } from "../types"

type Props = { open: boolean; required: boolean; config: Config | null; hasKey: boolean; onClose: () => void; onSave: (config: Config, key: string) => Promise<void> }

export function Settings({ open, required, config, hasKey, onClose, onSave }: Props) {
  const [draft, setDraft] = useState<Config>(config ?? defaultConfig)
  const [desired, setDesired] = useState((config?.desired ?? []).join("\n"))
  const [flags, setFlags] = useState((config?.red_flags ?? []).join("\n"))
  const [key, setKey] = useState("")
  const [error, setError] = useState("")
  const [saving, setSaving] = useState(false)

  function set<K extends keyof Config>(field: K, value: Config[K]) {
    setDraft((current) => ({ ...current, [field]: value }))
  }
  async function submit(event: FormEvent) {
    event.preventDefault()
    setError("")
    if (!draft.query.trim() || !draft.city.trim() || draft.max_price_kzt <= 0 || (!hasKey && !key.trim())) {
      setError("Укажите запрос, город, бюджет и ключ модели.")
      return
    }
    setSaving(true)
    try {
      await onSave({ ...draft, desired: desired.split("\n").map((s) => s.trim()).filter(Boolean), red_flags: flags.split("\n").map((s) => s.trim()).filter(Boolean) }, key.trim())
      setKey("")
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось сохранить настройки")
    } finally {
      setSaving(false)
    }
  }

  return <Dialog.Root open={open} onOpenChange={(next) => { if (!next && !required) onClose() }}>
    <Dialog.Portal>
      <Dialog.Overlay className="dialog-overlay" />
      <Dialog.Content className="settings-dialog" onEscapeKeyDown={(event) => { if (required) event.preventDefault() }} onPointerDownOutside={(event) => { if (required) event.preventDefault() }}>
        <div className="dialog-header">
          <div className="dialog-heading-icon"><SlidersHorizontal size={19} /></div>
          <div><Dialog.Title className="dialog-title">{required ? "Настроим ваш поиск" : "Настройки поиска"}</Dialog.Title><Dialog.Description className="dialog-description">Укажите, что вы ищете. Настройки можно изменить в любой момент.</Dialog.Description></div>
          {!required && <Dialog.Close asChild><Button variant="ghost" size="icon" aria-label="Закрыть"><X size={19} /></Button></Dialog.Close>}
        </div>
        <form onSubmit={submit} className="settings-form">
          <div className="form-section-label">ОСНОВНОЕ</div>
          <div className="form-grid">
            <label className="field field-wide">Что ищем<input value={draft.query} onChange={(e) => set("query", e.target.value)} placeholder="Например, ThinkPad T14" maxLength={120} required /></label>
            <label className="field">Город<input value={draft.city} onChange={(e) => set("city", e.target.value)} placeholder="Алматы" required /></label>
            <label className="field">Максимальная цена, ₸<input type="number" min="1" value={draft.max_price_kzt} onChange={(e) => set("max_price_kzt", Number(e.target.value))} required /></label>
            <label className="field">Свежесть, часов<input type="number" min="1" max="168" value={draft.max_age_hours} onChange={(e) => set("max_age_hours", Number(e.target.value))} /></label>
            <label className="field">Порог оценки<input type="number" min="1" max="10" value={draft.min_score} onChange={(e) => set("min_score", Number(e.target.value))} /></label>
            <label className="field field-wide">Ориентир цены, ₸ <span>необязательно</span><input type="number" min="1" value={draft.reference_price_kzt ?? ""} onChange={(e) => set("reference_price_kzt", e.target.value ? Number(e.target.value) : null)} placeholder="Например, средняя цена модели" /></label>
          </div>
          <div className="form-section-label">ЧТО ВАЖНО ПРИ ВЫБОРЕ</div>
          <div className="form-grid">
            <label className="field">Желаемые параметры <span>по одному в строке</span><textarea rows={3} value={desired} onChange={(e) => setDesired(e.target.value)} placeholder={"16 ГБ оперативной памяти\nSSD от 512 ГБ"} /></label>
            <label className="field">Красные флаги <span>по одному в строке</span><textarea rows={3} value={flags} onChange={(e) => setFlags(e.target.value)} placeholder={"После ремонта\nДефекты экрана"} /></label>
          </div>
          <div className="form-section-label">ПОДКЛЮЧЕНИЕ МОДЕЛИ</div>
          <label className="field">Ключ API {hasKey && <span className="key-status"><Check size={13} /> ключ сохранён</span>}<input type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} placeholder={hasKey ? "Оставьте пустым, чтобы сохранить текущий" : "Вставьте ключ"} /></label>
          <p className="privacy-note"><LockKeyhole size={14} /> Ключ хранится локально и не отображается после сохранения.</p>
          {error && <p className="form-error" role="alert">{error}</p>}
          <div className="dialog-footer">{!required && <Button variant="ghost" type="button" onClick={onClose}>Отмена</Button>}<Button type="submit" disabled={saving}>{saving ? "Сохраняем..." : "Сохранить настройки"}<ArrowRight size={16} /></Button></div>
        </form>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>
}
