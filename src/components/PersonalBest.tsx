import { memo } from 'react';
import type { Activity } from '../types';
import { useLocale } from '../hooks/useLocale';
import { parseMovingTime } from '../hooks/useActivities';

interface PersonalBestProps {
  activities: Activity[];
  onSelectActivity?: (a: Activity | null) => void;
}

function formatTime(seconds: number): string {
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = Math.floor(seconds % 60);
  if (h > 0)
    return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  return `${m}:${String(s).padStart(2, '0')}`;
}

type BestTimeField =
  | 'best_400m_time'
  | 'best_800m_time'
  | 'best_1k_time'
  | 'best_1600m_time'
  | 'best_2k_time'
  | 'best_5k_time'
  | 'best_10k_time'
  | 'best_half_marathon_time';

type PersonalBestDistance =
  | {
      key: string;
      bestTimeField: BestTimeField;
      targetKm: number;
      minPaceSeconds: number;
    }
  | { key: string; min: number; max: number };

const INDOOR_RUNNING_SUBTYPES = new Set([
  'indoor',
  'indoorrunning',
  'treadmill',
  'virtualrun',
]);

function isIndoorRun(activity: Activity): boolean {
  const subtype = (activity.subtype ?? '').toLowerCase().replace(/[\s_-]/g, '');
  return INDOOR_RUNNING_SUBTYPES.has(subtype);
}

const DISTANCES: PersonalBestDistance[] = [
  {
    key: '400M',
    bestTimeField: 'best_400m_time',
    targetKm: 0.4,
    minPaceSeconds: 90,
  },
  {
    key: '800M',
    bestTimeField: 'best_800m_time',
    targetKm: 0.8,
    minPaceSeconds: 90,
  },
  {
    key: '1K',
    bestTimeField: 'best_1k_time',
    targetKm: 1,
    minPaceSeconds: 90,
  },
  {
    key: '1.6K',
    bestTimeField: 'best_1600m_time',
    targetKm: 1.6,
    minPaceSeconds: 90,
  },
  {
    key: '2K',
    bestTimeField: 'best_2k_time',
    targetKm: 2,
    minPaceSeconds: 90,
  },
  {
    key: '5K',
    bestTimeField: 'best_5k_time',
    targetKm: 5,
    minPaceSeconds: 180,
  },
  {
    key: '10K',
    bestTimeField: 'best_10k_time',
    targetKm: 10,
    minPaceSeconds: 180,
  },
  {
    key: 'Half Marathon',
    bestTimeField: 'best_half_marathon_time',
    targetKm: 21.0975,
    minPaceSeconds: 180,
  },
  { key: 'Marathon', min: 41, max: 44 },
];

export const PersonalBest = memo(function PersonalBest({
  activities,
  onSelectActivity,
}: PersonalBestProps) {
  const { locale } = useLocale();

  const outdoorRuns = activities.filter(
    (a) => a.type === 'Run' && !isIndoorRun(a)
  );

  // Whole-activity PBs additionally require a valid GPS track.
  const runs = outdoorRuns.filter(
    (a) => a.summary_polyline && a.summary_polyline.length > 20
  );

  const labels: Record<string, string> =
    locale === 'zh'
      ? {
          '400M': '400米',
          '800M': '800米',
          '1K': '1公里',
          '1.6K': '1.6公里',
          '2K': '2公里',
          '5K': '5公里',
          '10K': '10公里',
          'Half Marathon': '半程马拉松',
          Marathon: '全程马拉松',
        }
      : {
          '400M': '400m',
          '800M': '800m',
          '1K': '1K',
          '1.6K': '1.6K',
          '2K': '2K',
          '5K': '5K',
          '10K': '10K',
          'Half Marathon': 'Half Marathon',
          Marathon: 'Marathon',
        };

  const bests = DISTANCES.map((distance) => {
    const { key } = distance;
    if ('bestTimeField' in distance) {
      const { bestTimeField, targetKm, minPaceSeconds } = distance;
      const matching = outdoorRuns.filter((a) => {
        const time = a[bestTimeField];
        if (typeof time !== 'number' || time <= 0) return false;
        const pacePerKm = time / targetKm;
        return pacePerKm >= minPaceSeconds && pacePerKm <= 480;
      });
      if (matching.length === 0) return { key, activity: null, time: 0 };
      const best = matching.reduce((b, a) =>
        a[bestTimeField]! < b[bestTimeField]! ? a : b
      );
      return { key, activity: best, time: best[bestTimeField]! };
    }

    const { min, max } = distance;
    const matching = runs.filter((a) => {
      const km = a.distance / 1000;
      if (km < min || km > max) return false;
      // Filter out GPS drift: pace must be reasonable (3:00/km ~ 8:00/km)
      const time = parseMovingTime(a.moving_time);
      const pacePerKm = time / km; // seconds per km
      return pacePerKm >= 180 && pacePerKm <= 480; // 3min/km to 8min/km
    });
    if (matching.length === 0) return { key, activity: null, time: 0 };
    const best = matching.reduce((b, a) => {
      return parseMovingTime(a.moving_time) < parseMovingTime(b.moving_time)
        ? a
        : b;
    });
    return { key, activity: best, time: parseMovingTime(best.moving_time) };
  });

  const hasBests = bests.some((b) => b.activity !== null);
  if (!hasBests) return null;

  return (
    <div className="rounded-xl border border-[var(--color-border)] bg-[var(--color-card)] px-4 py-3 hover:border-[var(--color-accent)]/30 hover:bg-[var(--color-accent)]/5 hover:shadow-[var(--color-accent)]/5 hover:shadow-lg">
      <h3 className="mb-2 flex items-center gap-1.5 text-sm font-semibold">
        <svg
          className="h-4 w-4 text-[var(--color-accent)]"
          fill="none"
          viewBox="0 0 24 24"
          stroke="currentColor"
          strokeWidth={2}
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            d="M5 3v4M3 5h4M6 17v4m-2-2h4m5-16l2.286 6.857L21 12l-5.714 2.143L13 21l-2.286-6.857L5 12l5.714-2.143L13 3z"
          />
        </svg>
        {locale === 'zh' ? '个人最佳' : 'Personal Best'}
      </h3>

      <div className="divide-y divide-[var(--color-border)]">
        {bests.map(({ key, activity, time }) => (
          <button
            type="button"
            disabled={!activity || !onSelectActivity}
            key={key}
            className={`flex w-full items-center justify-between gap-3 py-2 text-left ${
              activity
                ? '-mx-2 cursor-pointer rounded-lg px-2 transition-colors hover:bg-[var(--color-bg)]'
                : ''
            }`}
            onClick={() => activity && onSelectActivity?.(activity)}
          >
            <span className="text-xs text-[var(--color-text)]">
              {labels[key]}
            </span>
            <span
              className={`font-mono text-xs font-bold ${activity ? 'text-[var(--color-accent)]' : 'text-[var(--color-muted)]'}`}
            >
              {activity ? formatTime(time) : '--'}
            </span>
          </button>
        ))}
      </div>
    </div>
  );
});
