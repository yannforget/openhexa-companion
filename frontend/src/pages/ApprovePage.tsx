import { useEffect, useState } from "react";
import { Layout } from "@/components/Layout";
import { Alert } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ApiError,
  type SecretApproveData,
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

  useEffect(() => {
    if (!requestId) {
      setError("Missing approval request ID.");
      setLoading(false);
      return;
    }
    fetchApproveRequest(requestId)
      .then((loaded) => {
        setData(loaded);
        if (loaded.status === "approved" || loaded.status === "denied") {
          setDecision(loaded.status);
        }
      })
      .catch((err) => {
        setError(err instanceof ApiError ? err.message : "Failed to load approval request.");
      })
      .finally(() => setLoading(false));
  }, [requestId]);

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
            <CardTitle>Sign in required</CardTitle>
            <CardDescription>
              Sign in on your{" "}
              <a href="/account" className="text-primary underline-offset-4 hover:underline">
                account page
              </a>{" "}
              first, then reload this tab to approve pulling connection secrets.
            </CardDescription>
          </CardHeader>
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
            ) : (
              <div className="flex justify-end gap-2">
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
