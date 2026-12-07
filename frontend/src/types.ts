export type Config = {
  query: string
  city: string
  max_price_kzt: number
  max_age_hours: number
  min_score: number
  desired: string[]
  red_flags: string[]
  reference_price_kzt: number | null
  request_delay_seconds: number
  max_pages: number
  max_navigations: number
  watch_interval_seconds: number
  ai: { model: string; max_per_run: number; max_per_day: number; workers: number }
}

export type Listing = {
  id: number
  run_id: number
  listing: { url: string; title: string; price_kzt: number | null; city: string | null; published_at: string | null; image_url?: string | null }
  analysis: { score: number; summary: string; pros: string[]; risks: string[]; verdict: string } | null
  favorite: boolean
  included: boolean
  reason: string | null
}

export type Run = {
  id: number
  started_at: string
  status: string
  profile: Pick<Config, "query" | "city" | "max_price_kzt" | "min_score">
  saved: number
  analyzed: number
  included: number
  pending: number
  needs_retry: number
  collection_finished: boolean
  collection_error: string | null
  analysis_error: string | null
  analysis_retry_at: string | null
}
export type Job = { phase: string; run_id: number | null; run: Run | null; processed: number; error: string | null; watch?: boolean }
export type Bootstrap = { token: string; setup_completed: boolean; has_key: boolean; config: Config | null }

export const defaultConfig: Config = {
  query: "", city: "", max_price_kzt: 200000, max_age_hours: 72, min_score: 8,
  desired: [], red_flags: [], reference_price_kzt: null,
  request_delay_seconds: 1, max_pages: 10, max_navigations: 60, watch_interval_seconds: 120,
  ai: { model: "hy4-flash", max_per_run: 20, max_per_day: 50, workers: 3 },
}
