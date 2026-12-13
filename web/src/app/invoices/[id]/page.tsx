"use client";
import { useParams, useSearchParams } from "next/navigation";
import { ReviewScreen } from "@/components/review-screen";

export default function InvoiceReviewPage() {
  const { id } = useParams<{ id: string }>();
  const sp = useSearchParams();
  const qs = sp?.get("queue");
  // opened from the review queue: the queue's filters and this invoice's place in it
  const queue = qs !== null && qs !== undefined ? { qs, pos: Math.max(0, Number(sp?.get("pos")) || 0) } : null;
  return <ReviewScreen key={id} id={id} queue={queue} />;
}
