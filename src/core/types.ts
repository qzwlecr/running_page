export interface Activity {
  run_id: number;
  name: string;
  distance: number; // meters
  moving_time: string; // Python timedelta: "H:MM:SS[.ffffff]" or "N days, H:MM:SS[.ffffff]"
  type: 'Run' | string;
  subtype?: string;
  start_date: string;
  start_date_local: string;
  location_country: string | null;
  summary_polyline: string | null;
  average_heartrate: number | null;
  average_speed: number; // m/s
  elevation_gain: number | null;
  best_400m_time?: number | null; // seconds, estimated from FIT records
  best_800m_time?: number | null; // seconds, estimated from FIT records
  best_1k_time?: number | null; // seconds, estimated from FIT records
  best_1600m_time?: number | null; // seconds, estimated from FIT records
  best_2k_time?: number | null; // seconds, estimated from FIT records
  best_5k_time?: number | null; // seconds, estimated from FIT records
  best_10k_time?: number | null; // seconds, estimated from FIT records
  best_half_marathon_time?: number | null; // seconds, estimated from FIT records
  source: string;
  streak: number;
}

export type SportFilter = 'all' | 'Run';
