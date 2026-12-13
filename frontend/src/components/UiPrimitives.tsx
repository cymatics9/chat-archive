import React, { forwardRef } from "react";
import * as TooltipPrimitive from "@radix-ui/react-tooltip";
import * as ContextMenuPrimitive from "@radix-ui/react-context-menu";
import * as DropdownMenuPrimitive from "@radix-ui/react-dropdown-menu";
import * as PopoverPrimitive from "@radix-ui/react-popover";

const OVERLAY_COLLISION_PADDING = { top: 44, right: 14, bottom: 10, left: 10 };

export function TooltipProvider({ children }: { children: React.ReactNode }) {
  return (
    <TooltipPrimitive.Provider delayDuration={240} skipDelayDuration={260} disableHoverableContent>
      {children}
    </TooltipPrimitive.Provider>
  );
}

interface StatusIndicatorProps {
  dot?: "ok" | "warn" | "danger" | "neutral";
  className?: string;
  title?: string;
  children: React.ReactNode;
}

export function StatusIndicator({
  dot = "neutral",
  className = "",
  title,
  children,
}: StatusIndicatorProps) {
  const dotColor =
    dot === "ok"
      ? "bg-[var(--dot-ok)]"
      : dot === "warn"
      ? "bg-[var(--dot-warn)]"
      : dot === "danger"
      ? "bg-[var(--dot-danger)]"
      : "bg-[var(--dot-neutral)]";

  const textColor = dot === "danger" ? "text-[var(--text-danger)]" : "text-[var(--text-secondary)]";

  return (
    <span
      title={title}
      className={`inline-flex items-center gap-1.5 text-xs ${textColor} ${className}`}
    >
      <span aria-hidden="true" className={`h-1.5 w-1.5 shrink-0 rounded-full ${dotColor}`} />
      <span>{children}</span>
    </span>
  );
}

interface IconActionButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  label: string;
  active?: boolean;
  dot?: boolean;
  side?: "top" | "bottom" | "left" | "right";
  children: React.ReactNode;
}

export const IconActionButton = forwardRef<HTMLButtonElement, IconActionButtonProps>(
  ({ label, active = false, dot = false, side = "bottom", className = "", children, ...rest }, ref) => {
    return (
      <TooltipPrimitive.Root>
        <TooltipPrimitive.Trigger asChild>
          <button
            ref={ref}
            type="button"
            aria-label={label}
            className={`ca-titlebar-no-drag relative inline-flex h-[32px] w-[32px] shrink-0 items-center justify-center rounded-md transition-[background-color,color,transform] duration-150 active:scale-[0.95] disabled:pointer-events-none disabled:opacity-40 ${
              active
                ? "bg-[var(--surface-selected)] text-[var(--text-primary)]"
                : "text-[var(--text-secondary)] hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)]"
            } ${className}`}
            {...rest}
          >
            {children}
            {dot && (
              <span
                aria-hidden="true"
                className="absolute top-1.5 right-1.5 h-1.5 w-1.5 rounded-full bg-[var(--text-primary)]"
              />
            )}
          </button>
        </TooltipPrimitive.Trigger>
        <TooltipPrimitive.Portal>
          <TooltipPrimitive.Content
            side={side}
            sideOffset={6}
            collisionPadding={OVERLAY_COLLISION_PADDING}
            className="ca-tooltip-panel z-50 select-none rounded-md bg-[var(--tooltip-bg)] px-2.5 py-1 text-[11px] font-medium text-[var(--tooltip-text)] shadow-md"
          >
            {label}
          </TooltipPrimitive.Content>
        </TooltipPrimitive.Portal>
      </TooltipPrimitive.Root>
    );
  }
);
IconActionButton.displayName = "IconActionButton";

/* Styled Radix Popover */
export const Popover = PopoverPrimitive.Root;
export const PopoverTrigger = PopoverPrimitive.Trigger;

export const PopoverContent = forwardRef<
  React.ElementRef<typeof PopoverPrimitive.Content>,
  React.ComponentPropsWithoutRef<typeof PopoverPrimitive.Content>
>(({ className = "", sideOffset = 8, collisionPadding = OVERLAY_COLLISION_PADDING, ...props }, ref) => (
  <PopoverPrimitive.Portal>
    <PopoverPrimitive.Content
      ref={ref}
      sideOffset={sideOffset}
      collisionPadding={collisionPadding}
      className={`ca-menu-panel z-50 rounded-xl border border-[var(--border-control)] bg-[var(--surface-elevated)] p-3 text-[var(--text-primary)] shadow-xl outline-none ${className}`}
      {...props}
    />
  </PopoverPrimitive.Portal>
));
PopoverContent.displayName = "PopoverContent";

/* Styled Radix Dropdown Menu */
export const DropdownMenu = DropdownMenuPrimitive.Root;
export const DropdownMenuTrigger = DropdownMenuPrimitive.Trigger;
export const DropdownMenuSub = DropdownMenuPrimitive.Sub;

export const DropdownMenuContent = forwardRef<
  React.ElementRef<typeof DropdownMenuPrimitive.Content>,
  React.ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.Content>
>(({ className = "", sideOffset = 6, collisionPadding = OVERLAY_COLLISION_PADDING, ...props }, ref) => (
  <DropdownMenuPrimitive.Portal>
    <DropdownMenuPrimitive.Content
      ref={ref}
      sideOffset={sideOffset}
      collisionPadding={collisionPadding}
      className={`ca-menu-panel z-50 min-w-[180px] rounded-xl border border-[var(--border-control)] bg-[var(--surface-elevated)] p-1.5 text-xs text-[var(--text-primary)] shadow-xl outline-none ${className}`}
      {...props}
    />
  </DropdownMenuPrimitive.Portal>
));
DropdownMenuContent.displayName = "DropdownMenuContent";

export const DropdownMenuSubTrigger = forwardRef<
  React.ElementRef<typeof DropdownMenuPrimitive.SubTrigger>,
  React.ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.SubTrigger>
>(({ className = "", ...props }, ref) => (
  <DropdownMenuPrimitive.SubTrigger
    ref={ref}
    className={`flex cursor-default select-none items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs outline-none transition-colors data-[highlighted]:bg-[var(--surface-hover)] data-[state=open]:bg-[var(--surface-hover)] ${className}`}
    {...props}
  />
));
DropdownMenuSubTrigger.displayName = "DropdownMenuSubTrigger";

export const DropdownMenuSubContent = forwardRef<
  React.ElementRef<typeof DropdownMenuPrimitive.SubContent>,
  React.ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.SubContent>
>(({ className = "", sideOffset = 4, collisionPadding = OVERLAY_COLLISION_PADDING, ...props }, ref) => (
  <DropdownMenuPrimitive.Portal>
    <DropdownMenuPrimitive.SubContent
      ref={ref}
      sideOffset={sideOffset}
      collisionPadding={collisionPadding}
      className={`ca-menu-panel z-50 min-w-[172px] rounded-xl border border-[var(--border-control)] bg-[var(--surface-elevated)] p-1.5 text-xs text-[var(--text-primary)] shadow-xl outline-none ${className}`}
      {...props}
    />
  </DropdownMenuPrimitive.Portal>
));
DropdownMenuSubContent.displayName = "DropdownMenuSubContent";

export const DropdownMenuItem = forwardRef<
  React.ElementRef<typeof DropdownMenuPrimitive.Item>,
  React.ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.Item>
>(({ className = "", ...props }, ref) => (
  <DropdownMenuPrimitive.Item
    ref={ref}
    className={`flex cursor-default select-none items-center gap-2 rounded-lg px-2.5 py-1.5 text-xs outline-none transition-colors data-[disabled]:pointer-events-none data-[disabled]:opacity-40 data-[highlighted]:bg-[var(--surface-hover)] ${className}`}
    {...props}
  />
));
DropdownMenuItem.displayName = "DropdownMenuItem";

export const DropdownMenuSeparator = forwardRef<
  React.ElementRef<typeof DropdownMenuPrimitive.Separator>,
  React.ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.Separator>
>(({ className = "", ...props }, ref) => (
  <DropdownMenuPrimitive.Separator
    ref={ref}
    className={`my-1 h-px bg-[var(--border-subtle)] ${className}`}
    {...props}
  />
));
DropdownMenuSeparator.displayName = "DropdownMenuSeparator";

/* Styled Radix Context Menu (with Portal + Collision Flip + Submenus) */
export const ContextMenu = ContextMenuPrimitive.Root;
export const ContextMenuTrigger = ContextMenuPrimitive.Trigger;
export const ContextMenuSub = ContextMenuPrimitive.Sub;

export const ContextMenuContent = forwardRef<
  React.ElementRef<typeof ContextMenuPrimitive.Content>,
  React.ComponentPropsWithoutRef<typeof ContextMenuPrimitive.Content>
>(({ className = "", collisionPadding = OVERLAY_COLLISION_PADDING, ...props }, ref) => (
  <ContextMenuPrimitive.Portal>
    <ContextMenuPrimitive.Content
      ref={ref}
      collisionPadding={collisionPadding}
      className={`ca-menu-panel z-50 min-w-[186px] rounded-xl border border-[var(--border-control)] bg-[var(--surface-elevated)] p-1.5 text-xs text-[var(--text-primary)] shadow-xl outline-none ${className}`}
      {...props}
    />
  </ContextMenuPrimitive.Portal>
));
ContextMenuContent.displayName = "ContextMenuContent";

export const ContextMenuItem = forwardRef<
  React.ElementRef<typeof ContextMenuPrimitive.Item>,
  React.ComponentPropsWithoutRef<typeof ContextMenuPrimitive.Item>
>(({ className = "", ...props }, ref) => (
  <ContextMenuPrimitive.Item
    ref={ref}
    className={`flex cursor-default select-none items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs outline-none transition-colors data-[disabled]:pointer-events-none data-[disabled]:opacity-40 data-[highlighted]:bg-[var(--surface-hover)] ${className}`}
    {...props}
  />
));
ContextMenuItem.displayName = "ContextMenuItem";

export const ContextMenuSubTrigger = forwardRef<
  React.ElementRef<typeof ContextMenuPrimitive.SubTrigger>,
  React.ComponentPropsWithoutRef<typeof ContextMenuPrimitive.SubTrigger>
>(({ className = "", ...props }, ref) => (
  <ContextMenuPrimitive.SubTrigger
    ref={ref}
    className={`flex cursor-default select-none items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs outline-none transition-colors data-[disabled]:pointer-events-none data-[disabled]:opacity-40 data-[highlighted]:bg-[var(--surface-hover)] data-[state=open]:bg-[var(--surface-hover)] ${className}`}
    {...props}
  />
));
ContextMenuSubTrigger.displayName = "ContextMenuSubTrigger";

export const ContextMenuSubContent = forwardRef<
  React.ElementRef<typeof ContextMenuPrimitive.SubContent>,
  React.ComponentPropsWithoutRef<typeof ContextMenuPrimitive.SubContent>
>(({ className = "", sideOffset = 4, collisionPadding = OVERLAY_COLLISION_PADDING, ...props }, ref) => (
  <ContextMenuPrimitive.Portal>
    <ContextMenuPrimitive.SubContent
      ref={ref}
      sideOffset={sideOffset}
      collisionPadding={collisionPadding}
      className={`ca-menu-panel z-50 min-w-[178px] rounded-xl border border-[var(--border-control)] bg-[var(--surface-elevated)] p-1.5 text-xs text-[var(--text-primary)] shadow-xl outline-none ${className}`}
      {...props}
    />
  </ContextMenuPrimitive.Portal>
));
ContextMenuSubContent.displayName = "ContextMenuSubContent";

export const ContextMenuSeparator = forwardRef<
  React.ElementRef<typeof ContextMenuPrimitive.Separator>,
  React.ComponentPropsWithoutRef<typeof ContextMenuPrimitive.Separator>
>(({ className = "", ...props }, ref) => (
  <ContextMenuPrimitive.Separator
    ref={ref}
    className={`my-1 h-px bg-[var(--border-subtle)] ${className}`}
    {...props}
  />
));
ContextMenuSeparator.displayName = "ContextMenuSeparator";
