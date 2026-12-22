import { type FormEvent, useState } from "react";
import { FormError } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { ApiError } from "@/lib/api";
import { parseWorkspaceSlug } from "@/lib/utils";

interface WorkspaceTokenFormProps {
  submitLabel: string;
  disabled?: boolean;
  /** Rejects when the token is refused: the form then shows why and keeps its fields. */
  onSubmit: (slug: string, token: string) => Promise<void>;
}

/** Slug and token fields, used to sign in and to add a workspace. */
export function WorkspaceTokenForm({
  submitLabel,
  disabled = false,
  onSubmit,
}: WorkspaceTokenFormProps) {
  const [slug, setSlug] = useState("");
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await onSubmit(parseWorkspaceSlug(slug), token.trim());
      setSlug("");
      setToken("");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not check the token. Try again.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-4">
      {error && <FormError>{error}</FormError>}
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-1.5">
          <Label htmlFor="ws-slug">Workspace slug or address</Label>
          <Input
            id="ws-slug"
            placeholder="e.g. malaria-surveillance"
            autoComplete="off"
            required
            value={slug}
            onChange={(e) => setSlug(e.target.value)}
          />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="ws-token">Workspace token</Label>
          <Input
            id="ws-token"
            type="password"
            placeholder="Paste token"
            autoComplete="off"
            required
            value={token}
            onChange={(e) => setToken(e.target.value)}
          />
        </div>
      </div>
      <div className="flex justify-end">
        <Button type="submit" disabled={disabled || submitting}>
          {submitting ? "Checking token…" : submitLabel}
        </Button>
      </div>
    </form>
  );
}

/** Link to the OpenHEXA page listing the user's token for each workspace. */
export function AccessTokensLink({ openhexaUrl }: { openhexaUrl: string }) {
  return (
    <a
      href={`${openhexaUrl}/user/account`}
      target="_blank"
      rel="noopener noreferrer"
      className="text-primary underline underline-offset-4"
    >
      Account → Access tokens
    </a>
  );
}
