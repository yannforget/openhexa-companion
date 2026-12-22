import { useEffect, useState } from "react";
import { Layout } from "@/components/Layout";
import { AccessTokensLink, WorkspaceTokenForm } from "@/components/WorkspaceTokenForm";
import { Alert } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ApiError,
  type SecretApproveData,
  addWorkspace,
  fetchApproveRequest,
  submitApprove,
} from "@/lib/api";

export function ApprovePage() {
  const requestId = window.location.pathname.replace(/^\/approve\//, "").replace(/\/+$/, "");
  const [data, setData] = useState<SecretApproveData | null>(null);
  const [decision, setDecision] = useState<"approved" | "denied" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [minutesLeft, setMinutesLeft] = useState<number | null>(null);

  useEffect(() => {
    if (!requestId) {
      setError("Missing approval request ID.");
      setLoading(false);
      return;
    }
    loadRequest().finally(() => setLoading(false));
  }, [requestId]);

  useEffect(() => {
    if (data?.expires_in === undefined) return;
    const deadline = Date.now() + data.expires_in * 1000;
    const update = () => setMinutesLeft(Math.max(0, Math.ceil((deadline - Date.now()) / 60_000)));
    update();
    const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [data]);

  async function loadRequest() {
    try {
      const loaded = await fetchApproveRequest(requestId);
      setData(loaded);
      if (loaded.status === "approved" || loaded.status === "denied") {
        setDecision(loaded.status);
      }
    } catch (err) {
      setData(null);
      setError(err instanceof ApiError ? err.message : "Failed to load approval request.");
    }
  }

  async function decide(action: "approve" | "deny") {
    setError(null);
    setSubmitting(true);
    try {
      const result = await submitApprove(requestId, action);
      setDecision(result.status);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to record decision.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Layout title="Approve connection secret pull">
      {loading && <p className="text-sm text-muted-foreground">Loading approval request…</p>}

      {error && <Alert>{error}</Alert>}

      {data && !data.authenticated && (
        <Card>
          <CardHeader>
            <CardTitle>Sign in to see this request</CardTitle>
            <CardDescription>
              Enter the slug or address of any of your workspaces and its token. You'll find your
              tokens in OpenHEXA, under <AccessTokensLink openhexaUrl={data.openhexa_url ?? ""} />.
              Requests expire after 10 minutes.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <WorkspaceTokenForm
              submitLabel="Sign in"
              onSubmit={async (slug, token) => {
                await addWorkspace(slug, token);
                await loadRequest();
              }}
            />
          </CardContent>
        </Card>
      )}

      {data?.authenticated && (
        <Card>
          <CardHeader>
            <CardTitle>Allow one-time secret read?</CardTitle>
            <CardDescription>
              Signed in as <strong className="text-foreground">{data.user_email}</strong>.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <p className="text-sm text-muted-foreground">
              <strong className="text-foreground">{data.client_name}</strong> is requesting secret
              values for connection{" "}
              <code className="rounded bg-muted px-1.5 py-0.5 text-xs text-foreground">
                {data.connection}
              </code>{" "}
              in workspace{" "}
              <code className="rounded bg-muted px-1.5 py-0.5 text-xs text-foreground">
                {data.workspace}
              </code>
              . This approval can only be used once and does not expose your OpenHEXA workspace
              token.
            </p>

            {decision ? (
              <p className="text-sm font-medium text-foreground">
                {decision === "approved"
                  ? "Approved — return to your terminal and close this tab."
                  : "Denied — return to your terminal and close this tab."}
              </p>
            ) : minutesLeft === 0 ? (
              <p className="text-sm font-medium text-foreground">
                This request has expired. Run the command again in your terminal.
              </p>
            ) : (
              <div className="flex flex-wrap items-center justify-end gap-2">
                {minutesLeft !== null && (
                  <p className="mr-auto w-full text-xs text-muted-foreground sm:w-auto">
                    Expires in {minutesLeft} min
                  </p>
                )}
                <Button
                  type="button"
                  variant="outline"
                  disabled={submitting}
                  onClick={() => decide("deny")}
                >
                  Deny
                </Button>
                <Button type="button" disabled={submitting} onClick={() => decide("approve")}>
                  {submitting ? "Approving…" : "Approve once"}
                </Button>
              </div>
            )}
          </CardContent>
        </Card>
      )}
    </Layout>
  );
}
