// A compact role field like an email "To:" line (P7-32): chosen roles are chips, typing suggests
// matching roles, Enter or a click adds one, × or Backspace removes one. Replaces grids of
// checkboxes, which took a lot of room on servers with many roles.
import { useId, useMemo, useRef, useState, type KeyboardEvent } from "react";
import type { RoleOut } from "./api";

const hex = (color: number) => (color ? `#${color.toString(16).padStart(6, "0")}` : "transparent");

export function RoleInput({ label, roles, value, onChange, disabled = false, placeholder = "Type a role name…" }: {
  /** Accessible name of the field, e.g. "Roles allowed to request movies in 4K". */
  label: string;
  roles: RoleOut[];
  value: string[];
  onChange: (ids: string[]) => void;
  disabled?: boolean;
  placeholder?: string;
}) {
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const listId = useId();
  const byId = useMemo(() => new Map(roles.map((r) => [r.role_id, r])), [roles]);
  // Roles that can be picked: not managed by a bot or integration, not deleted, not chosen yet.
  const matches = useMemo(() => {
    const q = text.trim().toLowerCase();
    const free = roles.filter((r) => !r.managed && !r.deleted && !value.includes(r.role_id));
    const hits = q ? free.filter((r) => r.name.toLowerCase().includes(q)) : free;
    // Names starting with what was typed first, then the rest in Discord's order.
    return q ? [...hits.filter((r) => r.name.toLowerCase().startsWith(q)), ...hits.filter((r) => !r.name.toLowerCase().startsWith(q))] : hits;
  }, [roles, value, text]);
  const shown = open && !disabled;
  const current = Math.min(active, Math.max(matches.length - 1, 0));

  const add = (id: string) => {
    onChange([...value, id]);
    setText("");
    setActive(0);
    input.current?.focus();
  };
  const remove = (id: string) => {
    onChange(value.filter((x) => x !== id));
    input.current?.focus();
  };
  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setOpen(true);
      setActive(matches.length ? (current + 1) % matches.length : 0);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setOpen(true);
      setActive(matches.length ? (current - 1 + matches.length) % matches.length : 0);
    } else if (e.key === "Enter" || (e.key === "Tab" && shown && text.trim() && matches.length)) {
      if (shown && matches[current]) {
        e.preventDefault();
        add(matches[current].role_id);
      } else if (e.key === "Enter") {
        e.preventDefault();  // never submit a form from here
      }
    } else if (e.key === "Escape") {
      if (shown) {
        e.preventDefault();
        setOpen(false);
      }
    } else if (e.key === "Backspace" && !text && value.length) {
      remove(value[value.length - 1]);
    }
  };

  return (
    <div className={`role-input${disabled ? " disabled" : ""}`} onClick={() => input.current?.focus()}>
      <ul className="role-input-chips" aria-label={`${label}: chosen`}>
        {value.map((id) => {
          const role = byId.get(id);
          const name = role ? role.name : "Unknown role";
          return (
            <li key={id} className="badge neutral role-input-chip">
              <span className="role-dot" style={{ background: hex(role?.color ?? 0) }} aria-hidden="true" />
              {name}
              {!disabled ? (
                <button type="button" className="role-input-remove" aria-label={`Remove ${name}`}
                        onClick={(e) => { e.stopPropagation(); remove(id); }}>×</button>
              ) : null}
            </li>
          );
        })}
      </ul>
      <input
        ref={input}
        type="text"
        role="combobox"
        aria-label={label}
        aria-expanded={shown}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={shown && matches[current] ? `${listId}-${matches[current].role_id}` : undefined}
        disabled={disabled}
        value={text}
        placeholder={value.length ? "" : placeholder}
        spellCheck={false}
        autoComplete="off"
        onChange={(e) => { setText(e.target.value); setOpen(true); setActive(0); }}
        onFocus={() => setOpen(true)}
        // Leftover text isn't a role and isn't saved: clear it rather than leave it looking chosen.
        onBlur={() => { setOpen(false); setText(""); }}
        onKeyDown={onKey}
      />
      {shown ? (
        <ul id={listId} role="listbox" aria-label={`${label}: suggestions`} className="role-input-list">
          {matches.length ? matches.map((r, i) => (
            <li key={r.role_id} id={`${listId}-${r.role_id}`} role="option" aria-selected={i === current}
                className={i === current ? "active" : undefined}
                // mousedown, not click: the input's blur would close the list before a click lands.
                onMouseDown={(e) => { e.preventDefault(); add(r.role_id); }}
                onMouseEnter={() => setActive(i)}>
              <span className="role-dot" style={{ background: hex(r.color) }} aria-hidden="true" /> {r.name}
            </li>
          )) : (
            <li className="muted small role-input-none" aria-disabled="true">{text.trim() ? "No role matches" : "Every role is chosen"}</li>
          )}
        </ul>
      ) : null}
    </div>
  );
}
