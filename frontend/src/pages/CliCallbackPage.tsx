import { Check, Copy } from "lucide-react";
import { useState } from "react";
import { Layout } from "@/components/Layout";
import { Alert } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export function CliCallbackPage() {
  const params = new URLSearchParams(window.location.search);
  const code = params.get("code") ?? "";
  const state = params.get("state") ?? "";
  const error = params.get("error") ?? "";
  const [copied, setCopied] = useState(false);

  const payload = code && state ? `${code}.${state}` : "";

  async function handleCopy() {
    if (!payload) return;
    await navigator.clipboard.writeText(payload);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 2000);
  }

  return (
    <Layout title="Finish CLI login">
      {error && (
        <Alert>
          {error === "access_denied"
            ? "The login was cancelled. You can close this tab."
            : `The login failed: ${error}`}
        </Alert>
      )}

      {!error && !payload && (
        <Alert>
          The authorization code is missing. Run <code>hexa auth login</code> again from your terminal.
        </Alert>
      )}

      {payload && (
        <Card>
          <CardHeader>
            <CardTitle>Paste this code into your terminal</CardTitle>
            <CardDescription>
              Copy this code and paste it into the terminal where you ran{" "}
              <code className="text-xs">hexa auth login</code>. It can be used once and expires after 5
              minutes.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="flex items-center gap-2">
              <code className="flex-1 overflow-x-auto rounded-md border border-border bg-muted px-3 py-2 font-mono text-xs break-all select-all">
                {payload}
              </code>
              <Button type="button" onClick={handleCopy}>
                {copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
                {copied ? "Copied" : "Copy"}
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">
              You can close this tab once your terminal confirms the login.
            </p>
          </CardContent>
        </Card>
      )}
    </Layout>
  );
}
