import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import * as Popover from "@radix-ui/react-popover";
import { Check, ChevronDown, Search, X } from "lucide-react";
import { Portrait } from "./Portrait";
import "./choice-menu.css";

type Choice = { value: string | number; label: string; count?: number };
type Props = {
  items: Choice[];
  value: string | number | null | undefined;
  onValueChange: (value: string) => void;
  label: string;
  disabled?: boolean;
  className?: string;
  flyout?: boolean;
  monthGrid?: boolean;
  conversationId?: number;
  "data-testid"?: string;
};

export function ChoiceMenu({ items, value, onValueChange, label, disabled, flyout, monthGrid, className = "",
                              conversationId, "data-testid": testId }: Props) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const isMember = conversationId != null;
  const searchable = !monthGrid && (isMember || items.length > 10);
  const selected = items.findIndex(item => String(item.value) === String(value ?? ""));
  const current = items[selected];
  const needle = query.trim().toLocaleLowerCase();
  const visible = needle ? items.filter(item =>
    (item.label + " " + item.value).toLocaleLowerCase().includes(needle)) : items;
  const cursor = Math.min(active, visible.length - 1);

  function toggle(next: boolean) {
    if (next) { setQuery(""); setActive(Math.max(0, selected)); }
    setOpen(next);
  }
  function choose(item: Choice) {
    onValueChange(String(item.value));
    toggle(false);
  }
  function onKey(event: KeyboardEvent) {
    if (event.nativeEvent.isComposing) return;
    if (monthGrid && event.key === "ArrowRight") setActive((cursor+1) % visible.length);
    else if (monthGrid && event.key === "ArrowLeft") setActive((cursor+visible.length-1) % visible.length);
    else if (monthGrid && event.key === "ArrowDown") setActive(Math.min(cursor+3, visible.length-1));
    else if (monthGrid && event.key === "ArrowUp") setActive(Math.max(0,cursor-3));
    else if (event.key === "ArrowDown") setActive((cursor+1) % Math.max(1,visible.length));
    else if (event.key === "ArrowUp") setActive(cursor <= 0 ? Math.max(0,visible.length-1) : cursor-1);
    else if (event.key === "Enter" || (!searchable && event.key === " ")) {
      if (visible[cursor]) choose(visible[cursor]);
    } else if (event.key === "Home" && !searchable) setActive(0);
    else if (event.key === "End" && !searchable) setActive(Math.max(0,visible.length-1));
    else return;
    event.preventDefault();
    event.stopPropagation();
  }
  useEffect(() => {
    if (!open || monthGrid) return;
    const box = list.current;
    const target = box?.children[cursor];
    if (!box || !target) return;
    const item = target.getBoundingClientRect(), view = box.getBoundingClientRect();
    if (item.top < view.top) box.scrollTop -= view.top - item.top;
    else if (item.bottom > view.bottom) box.scrollTop += item.bottom - view.bottom;
  }, [open, cursor, query, monthGrid]);
  const focusId = cursor >= 0 ? id+"-"+cursor : undefined;
  return <Popover.Root open={open} onOpenChange={toggle}>
    <Popover.Trigger asChild>
      <button type="button" ref={trigger} data-testid={testId} disabled={disabled || !items.length}
        aria-label={label} className={"ca-choice " + className} data-flyout={flyout}
        onKeyDown={e => { if (e.key==="ArrowDown" || e.key==="ArrowUp") { e.preventDefault(); toggle(true); } }}>
        <span>{current?.label ?? items[0]?.label ?? "暂无选项"}</span>
        {isMember && current?.count != null && <small>{current.count.toLocaleString()}</small>}
        <ChevronDown size={15} aria-hidden/>
      </button>
    </Popover.Trigger>
    <Popover.Portal container={trigger.current?.closest("dialog") ?? undefined}>
      <Popover.Content className="ca-menu-panel ca-options" aria-label={label+"选项"}
        side={flyout?"left":"bottom"} align="start" sideOffset={flyout?21:5} collisionPadding={12} data-members={isMember} data-months={monthGrid}
        onOpenAutoFocus={e=>{
          e.preventDefault();
          (input.current ?? list.current)?.focus({preventScroll:true});
          if (!monthGrid) {
            const box = list.current;
            const row = box?.children[selected];
            if (box && row) requestAnimationFrame(()=>{
              if (!row.isConnected) return;
              box.scrollTop += row.getBoundingClientRect().top-box.getBoundingClientRect().top-(box.clientHeight-row.clientHeight)/2;
            });
          }
        }}>
        {searchable && <div className="ca-option-search">
          <Search size={15} aria-hidden/>
          <input ref={input} type="text" role="combobox" aria-controls={id} aria-expanded
            aria-activedescendant={focusId} aria-label={isMember?"搜索成员":"搜索选项"}
            placeholder={isMember?"搜索成员":"搜索"} value={query} onKeyDown={onKey}
            onChange={e=>{setQuery(e.target.value);setActive(0)}}/>
          {query && <button type="button" aria-label="清空关键词" onClick={()=>{
            setQuery(""); setActive(0); input.current?.focus();
          }}><X size={14}/></button>}
        </div>}
        <div ref={list} id={id} role="listbox" aria-label={label} tabIndex={searchable?-1:0}
          aria-activedescendant={searchable?undefined:focusId} onKeyDown={onKey}>
          {visible.map((item,i)=>{
            const checked = item === current;
            return <div key={item.value} id={id+"-"+i} role="option" aria-selected={checked}
              data-active={i===cursor} onPointerMove={()=>setActive(i)}
              onMouseDown={e=>e.preventDefault()} onClick={()=>choose(item)}>
              {isMember && item.value !== "" &&
                <Portrait conversationId={conversationId} senderUid={String(item.value)} size={26}/>}
              <span title={item.label}>{item.label}</span>
              {item.count != null && <small>{item.count.toLocaleString()}</small>}
              {!monthGrid && <Check size={15} aria-hidden style={{visibility: checked?"visible":"hidden"}}/>}
            </div>;
          })}
          {!visible.length && <p role="status">无匹配结果</p>}
        </div>
      </Popover.Content>
    </Popover.Portal>
  </Popover.Root>;
}
