import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";

interface LayoutProps {
  title: string;
  userEmail?: string | null;
  version?: string | null;
  onLogout?: () => void;
  children: ReactNode;
}

export function Layout({ title, userEmail, version, onLogout, children }: LayoutProps) {
  return (
    <div className="min-h-screen flex flex-col">
      <header className="border-b border-border bg-card">
        <div className="mx-auto flex w-full max-w-3xl items-center justify-between gap-4 px-6 py-4">
          <div className="flex items-center gap-3">
            <img src="/logo.svg" alt="" className="h-7 w-7" />
            <div>
              <h1 className="text-base font-semibold leading-tight">{title}</h1>
            </div>
          </div>
          {userEmail && onLogout && (
            <div className="flex items-center gap-3 text-sm text-muted-foreground">
              <span>
                Signed in as <strong className="text-foreground">{userEmail}</strong>
              </span>
              <Button variant="ghost" size="sm" onClick={onLogout}>
                Sign out
              </Button>
            </div>
          )}
        </div>
      </header>

      <main className="mx-auto w-full max-w-3xl flex-1 space-y-6 px-6 py-8">{children}</main>

      <footer className="border-t border-border py-4 text-center text-xs text-muted-foreground">
        OpenHEXA Companion{version ? ` v${version}` : ""}
      </footer>
    </div>
  );
}
