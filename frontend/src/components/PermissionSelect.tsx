import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import type { PresetId, PresetInfo } from "@/lib/api";

const NO_ACCESS = "__none__";

interface PermissionSelectProps<Value extends PresetId | null> {
  id?: string;
  /** What the permission is for, for screen readers. */
  label: string;
  presets: PresetInfo[];
  /** `null` stands for no access. */
  value: Value;
  disabled?: boolean;
  allowNoAccess?: boolean;
  onChange: (value: Value) => void;
}

/** Permission level of a workspace, with what each level allows in the menu. */
export function PermissionSelect<Value extends PresetId | null>({
  id,
  label,
  presets,
  value,
  disabled = false,
  allowNoAccess = false,
  onChange,
}: PermissionSelectProps<Value>) {
  return (
    <Select
      value={value ?? NO_ACCESS}
      disabled={disabled}
      onValueChange={(next) => onChange((next === NO_ACCESS ? null : next) as Value)}
    >
      <SelectTrigger id={id} aria-label={label}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent align="end" className="w-72 max-w-[calc(100vw-2rem)]">
        {allowNoAccess && <SelectItem value={NO_ACCESS}>No access</SelectItem>}
        {presets.map((preset) => (
          <SelectItem key={preset.id} value={preset.id} description={preset.summary}>
            {preset.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
