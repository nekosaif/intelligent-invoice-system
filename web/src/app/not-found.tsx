import { EmptyState } from "@/components/ui/kit";

export default function NotFound() {
  return (
    <main className="px-6">
      <EmptyState title="Page not found" href="/files" action="Go to files">There is no page at this address.</EmptyState>
    </main>
  );
}
