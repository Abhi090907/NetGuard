import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { chartTick } from "@/lib/format";

const AXIS_TICK = { fill: "#7d88a3", fontSize: 11 };
const GRID_STROKE = "rgba(100, 110, 136, 0.16)";
const REFERENCE_STROKE = "rgba(251, 191, 36, 0.55)";

export interface Series {
  key: string;
  name: string;
  color: string;
}

export interface ChartPoint {
  time: string;
  [key: string]: string | number | null;
}

interface TooltipEntry {
  dataKey?: string | number;
  name?: string;
  value?: number | string;
  color?: string;
}

/** Shared tooltip: glass card, local-time label, one row per series. */
function ChartTooltip({
  active,
  payload,
  label,
  formatValue,
}: {
  active?: boolean;
  payload?: TooltipEntry[];
  label?: string;
  formatValue?: (value: number, seriesName: string) => string;
}) {
  if (!active || !payload || payload.length === 0) return null;
  return (
    <div className="glass-card px-3 py-2.5 text-xs shadow-2xl">
      <p className="mb-1.5 font-medium text-mist-300">
        {label
          ? new Date(label).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })
          : ""}
      </p>
      <div className="space-y-1">
        {payload.map((entry, index) => (
          <div key={`${entry.dataKey ?? index}`} className="flex items-center gap-2">
            <span
              className="h-2 w-2 flex-none rounded-full"
              style={{ backgroundColor: entry.color ?? "#818cf8" }}
            />
            <span className="text-mist-400">{entry.name}</span>
            <span className="ml-auto pl-4 font-mono text-mist-100">
              {formatValue
                ? formatValue(Number(entry.value), entry.name ?? String(entry.dataKey))
                : String(entry.value ?? 0)}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

export interface ReferenceSpec {
  y: number;
  label?: string;
  stroke?: string;
}

/**
 * Time-series chart (line by default, area for a single series) with a shared
 * time axis and threshold reference lines.
 */
export function TimeSeriesChart({
  data,
  series,
  height = 260,
  type = "line",
  formatValue,
  references = [],
  yDomain,
}: {
  data: ChartPoint[];
  series: Series[];
  height?: number;
  type?: "line" | "area";
  formatValue?: (value: number, seriesName: string) => string;
  references?: ReferenceSpec[];
  yDomain?: [number | string, number | string];
}) {
  const tooltip = <ChartTooltip formatValue={formatValue} />;

  const content =
    type === "area" ? (
      <AreaChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
        <defs>
          {series.map((s) => (
            <linearGradient key={s.key} id={`grad-${s.key}`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={s.color} stopOpacity={0.32} />
              <stop offset="100%" stopColor={s.color} stopOpacity={0.02} />
            </linearGradient>
          ))}
        </defs>
        <CartesianGrid stroke={GRID_STROKE} vertical={false} />
        <XAxis
          dataKey="time"
          tick={AXIS_TICK}
          tickLine={false}
          axisLine={false}
          tickFormatter={chartTick}
          minTickGap={48}
        />
        <YAxis tick={AXIS_TICK} tickLine={false} axisLine={false} width={44} domain={yDomain ?? [0, "auto"]} />
        <Tooltip content={tooltip} />
        {references.map((ref) => (
          <ReferenceLine
            key={ref.label ?? ref.y}
            y={ref.y}
            stroke={ref.stroke ?? REFERENCE_STROKE}
            strokeDasharray="4 4"
            label={
              ref.label
                ? { value: ref.label, position: "insideTopRight", fill: "#fbbf24", fontSize: 10 }
                : undefined
            }
          />
        ))}
        {series.map((s) => (
          <Area
            key={s.key}
            type="monotone"
            dataKey={s.key}
            name={s.name}
            stroke={s.color}
            strokeWidth={2}
            fill={`url(#grad-${s.key})`}
            dot={{ r: 2.5, fill: s.color, strokeWidth: 0 }}
            activeDot={{ r: 4, strokeWidth: 0 }}
            isAnimationActive={false}
            connectNulls={false}
          />
        ))}
      </AreaChart>
    ) : (
      <LineChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
        <CartesianGrid stroke={GRID_STROKE} vertical={false} />
        <XAxis
          dataKey="time"
          tick={AXIS_TICK}
          tickLine={false}
          axisLine={false}
          tickFormatter={chartTick}
          minTickGap={48}
        />
        <YAxis tick={AXIS_TICK} tickLine={false} axisLine={false} width={44} domain={yDomain ?? [0, "auto"]} />
        <Tooltip content={tooltip} />
        {references.map((ref) => (
          <ReferenceLine
            key={ref.label ?? ref.y}
            y={ref.y}
            stroke={ref.stroke ?? REFERENCE_STROKE}
            strokeDasharray="4 4"
            label={
              ref.label
                ? { value: ref.label, position: "insideTopRight", fill: "#fbbf24", fontSize: 10 }
                : undefined
            }
          />
        ))}
        {series.map((s) => (
          <Line
            key={s.key}
            type="monotone"
            dataKey={s.key}
            name={s.name}
            stroke={s.color}
            strokeWidth={2}
            dot={{ r: 2.5, fill: s.color, strokeWidth: 0 }}
            activeDot={{ r: 4, strokeWidth: 0 }}
            isAnimationActive={false}
            connectNulls={false}
          />
        ))}
      </LineChart>
    );

  return (
    <div style={{ height }} className="w-full">
      <ResponsiveContainer width="100%" height="100%">
        {content}
      </ResponsiveContainer>
    </div>
  );
}

/** Simple labelled bar chart (e.g. device status distribution). */
export function SimpleBars({
  data,
  color = "#818cf8",
  height = 220,
  xKey = "name",
  yKey = "value",
}: {
  data: Array<Record<string, string | number>>;
  color?: string;
  height?: number;
  xKey?: string;
  yKey?: string;
}) {
  return (
    <div style={{ height }} className="w-full">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid stroke={GRID_STROKE} vertical={false} />
          <XAxis dataKey={xKey} tick={AXIS_TICK} tickLine={false} axisLine={false} />
          <YAxis tick={AXIS_TICK} tickLine={false} axisLine={false} width={36} allowDecimals={false} />
          <Tooltip
            cursor={{ fill: "rgba(148, 163, 184, 0.06)" }}
            contentStyle={{
              backgroundColor: "rgba(10, 16, 31, 0.95)",
              border: "1px solid rgba(148, 163, 184, 0.2)",
              borderRadius: 12,
              fontSize: 12,
              color: "#e8edf7",
            }}
            labelStyle={{ color: "#cdd6e6" }}
          />
          <Bar dataKey={yKey} fill={color} radius={[6, 6, 0, 0]} isAnimationActive={false} maxBarSize={42} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
