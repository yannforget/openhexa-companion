import type { PresetInfo } from "@/lib/api";

/** Explains what each permission level allows. */
export function PresetLegend({ presets }: { presets: PresetInfo[] }) {
  return (
    <dl className="grid gap-4 rounded-md bg-muted px-4 py-3 text-xs sm:grid-cols-2">
      {presets.map((preset) => (
        <div key={preset.id} className="space-y-1">
          <dt className="font-semibold text-foreground">{preset.label}</dt>
          <dd className="text-muted-foreground">{preset.description}</dd>
        </div>
      ))}
    </dl>
  );
}
