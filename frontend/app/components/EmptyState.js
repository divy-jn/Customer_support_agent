export default function EmptyState({
  icon,
  title = "Nothing here yet",
  description = "",
  action = null,
}) {
  return (
    <div className="flex flex-col items-center justify-center px-4 py-12 text-center">
      <div aria-hidden="true" className="mb-3 grid size-9 place-items-center rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-subtle)] text-[var(--text-secondary)]">
        {icon || (
          <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
            <path d="M21 12l-3-7H6l-3 7v6a1 1 0 0 0 1 1h16a1 1 0 0 0 1-1v-6ZM3 12h5l2 3h4l2-3h5" />
          </svg>
        )}
      </div>
      <h3 className="text-sm font-semibold">{title}</h3>
      {description && <p className="mt-1 max-w-xs text-sm text-[var(--text-secondary)]">{description}</p>}
      {action && (
        <button type="button" onClick={action.onClick} className="ui-button ui-button-primary mt-4 px-4 py-2 text-sm">
          {action.label}
        </button>
      )}
    </div>
  );
}
