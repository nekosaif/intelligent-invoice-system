import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

export const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ledger disabled:pointer-events-none disabled:opacity-50 [&_svg]:size-4 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        primary: "bg-ledger text-white hover:bg-ledger-deep",
        secondary: "border border-rule-strong bg-sheet text-ink hover:bg-shade",
        ghost: "text-ink-2 hover:bg-shade hover:text-ink",
      },
      size: { sm: "h-7 px-2.5 text-meta", md: "h-8 px-3", lg: "h-9 px-4" }, // lg sits next to 36px fields and selects
    },
    defaultVariants: { variant: "secondary", size: "md" },
  },
);

export function Button({ className, variant, size, type = "button", ...props }: ComponentProps<"button"> & VariantProps<typeof buttonVariants>) {
  return <button type={type} className={cn(buttonVariants({ variant, size }), className)} {...props} />;
}
