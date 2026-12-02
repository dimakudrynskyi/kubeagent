import { ChevronLeft, ChevronRight } from "lucide-react";
import { Button } from "./button";

/** Bottom bar of a paginated table: count, page n / N, prev / next. */
export function Pagination({ page, pages, count, noun, hasPrev, hasNext, onPage }: { page: number; pages: number; count?: number; noun?: string; hasPrev: boolean; hasNext: boolean; onPage: (p: number) => void }) {
  return (
    <div className="flex flex-wrap items-center gap-3 text-sm">
      {count != null && (
        <span className="text-muted-foreground tabular-nums">
          {count.toLocaleString("en-US")} {noun}
        </span>
      )}
      <div className="ml-auto flex items-center gap-2">
        <span className="text-muted-foreground tabular-nums">
          page {page} / {pages}
        </span>
        <Button variant="outline" size="sm" disabled={!hasPrev} onClick={() => onPage(page - 1)}>
          <ChevronLeft aria-hidden />
          prev
        </Button>
        <Button variant="outline" size="sm" disabled={!hasNext} onClick={() => onPage(page + 1)}>
          next
          <ChevronRight aria-hidden />
        </Button>
      </div>
    </div>
  );
}
