import { useState } from "react";
import * as Popover from "@radix-ui/react-popover";
import { CalendarDays } from "lucide-react";
import { useReducedMotion } from "motion/react";
import { DayPicker, useDayPicker, type DropdownProps } from "react-day-picker";
import { ChoiceMenu } from "./ChoiceMenu";
import { zhCN } from "react-day-picker/locale";
import "react-day-picker/style.css";
import "./date-control.css";

interface DateControlProps {
  value: string;
  onChange: (value: string) => void;
  label: string;
  shortLabel?: string;
  className?: string;
  testId?: string;
  min?: string;
  max?: string;
}

function readCalendarDate(value: string): Date | undefined {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return undefined;
  const [year, month, day] = value.split("-").map(Number);
  const date = new Date(0);
  // Civil calendar days are intentionally independent of UTC conversion.
  date.setHours(12, 0, 0, 0);
  date.setFullYear(year, month - 1, day);
  return year > 0 && writeCalendarDate(date) === value ? date : undefined;
}

function writeCalendarDate(date: Date): string {
  const year = String(date.getFullYear()).padStart(4, "0");
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

const CALENDAR_LABELS = {
  labelNav: () => "月份导航",
  labelDayButton: (date: Date, modifiers: { selected?: boolean; today?: boolean }) =>
    `${date.toLocaleDateString("zh-CN", { dateStyle: "full" })}${modifiers.today ? "，今天" : ""}${modifiers.selected ? "，已选" : ""}`,
  labelMonthDropdown: () => "选择月份",
  labelYearDropdown: () => "选择年份",
  labelPrevious: () => "上个月",
  labelNext: () => "下个月",
};

function CalendarOptions({options, value, disabled, year}: DropdownProps & {year?:boolean}) {
  const {months, goToMonth} = useDayPicker();
  return <ChoiceMenu monthGrid={!year} label={year ? "选择年份" : "选择月份"}
    value={String(value ?? "")} disabled={disabled}
    items={(options || []).filter(option=>!option.disabled).map(({value,label})=>({value,label}))}
    onValueChange={next=>{
      const month = new Date(months[0].date);
      month.setDate(1);
      if (year) month.setFullYear(Number(next));
      else month.setMonth(Number(next));
      goToMonth(month);
    }}/>;
}

const calendarMenus = {
  MonthsDropdown: (props:DropdownProps) => <CalendarOptions {...props}/>,
  YearsDropdown: (props:DropdownProps) => <CalendarOptions {...props} year/>,
};

export function DateControl({ value, onChange, label, shortLabel, className, testId, min, max }: DateControlProps) {
  const [open, setOpen] = useState(false);
  const reduceMotion = useReducedMotion();
  const selected = readCalendarDate(value);
  const minDate = readCalendarDate(min || "");
  const maxDate = readCalendarDate(max || "");
  const today = new Date();
  const todayYear = today.getFullYear();
  const startMonth = minDate ?? new Date(Math.min(todayYear - 100, selected?.getFullYear() ?? todayYear), 0);
  const endMonth = maxDate ?? new Date(Math.max(2099, todayYear + 10, selected?.getFullYear() ?? todayYear), 11);
  const targetMonth = selected ?? today;
  const defaultMonth = targetMonth < startMonth ? startMonth : targetMonth > endMonth ? endMonth : targetMonth;
  const disabledDays = [
    ...(minDate ? [{ before: minDate }] : []),
    ...(maxDate ? [{ after: maxDate }] : []),
  ];

  function selectDate(date: Date | undefined) {
    onChange(date ? writeCalendarDate(date) : "");
    setOpen(false);
  }

  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <Popover.Trigger asChild>
        <button
          type="button"
          className={`ca-date-trigger${className ? ` ${className}` : ""}`}
          aria-label={selected ? `${label} ${value}` : label}
          data-testid={testId}
          data-value={selected ? value : ""}
        >
          <CalendarDays aria-hidden size={14} />
          <span>{selected ? value : shortLabel ?? label}</span>
        </button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          align="start"
          sideOffset={6}
          collisionPadding={10}
          onOpenAutoFocus={(event) => event.preventDefault()}
          aria-label={label}
          className="ca-date-popover"
        >
          <DayPicker
            mode="single"
            selected={selected}
            onSelect={selectDate}
            defaultMonth={defaultMonth}
            startMonth={startMonth}
            endMonth={endMonth}
            disabled={disabledDays}
            captionLayout="dropdown"
            components={calendarMenus}
            navLayout="around"
            locale={zhCN}
            labels={CALENDAR_LABELS}
            autoFocus
            fixedWeeks
            animate={!reduceMotion}
          />
          {selected && (
            <button type="button" className="ca-date-clear ca-btn-ghost" onClick={() => selectDate(undefined)}>
              清除日期
            </button>
          )}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

interface DateRangeControlProps {
  start: string;
  end: string;
  onStartChange: (value: string) => void;
  onEndChange: (value: string) => void;
  startLabel?: string;
  endLabel?: string;
  startTestId?: string;
  endTestId?: string;
  className?: string;
}

export function DateRangeControl({
  start,
  end,
  onStartChange,
  onEndChange,
  startLabel = "开始日期",
  endLabel = "结束日期",
  startTestId,
  endTestId,
  className,
}: DateRangeControlProps) {
  return (
    <div className={`ca-date-range${className ? ` ${className}` : ""}`} role="group" aria-label="日期范围">
      <DateControl value={start} onChange={onStartChange} label={startLabel} shortLabel="开始" testId={startTestId} />
      <span aria-hidden>–</span>
      <DateControl value={end} onChange={onEndChange} label={endLabel} shortLabel="结束" testId={endTestId} />
    </div>
  );
}
