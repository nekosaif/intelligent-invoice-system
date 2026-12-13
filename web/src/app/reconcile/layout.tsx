import { AppShell } from "@/components/app-shell";

export default function ReconcileLayout({ children }: { children: React.ReactNode }) {
  return <AppShell>{children}</AppShell>;
}
