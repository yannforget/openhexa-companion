import { AccountPage } from "@/pages/AccountPage";
import { ConnectPage } from "@/pages/ConnectPage";

export function App() {
  const path = window.location.pathname.replace(/\/+$/, "");
  if (path === "/connect") {
    return <ConnectPage />;
  }
  return <AccountPage />;
}
