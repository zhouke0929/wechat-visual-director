type Props = {
  label: string;
  message?: string;
  pending: boolean;
  retry: () => Promise<void>;
};

export function PanelRetry({ label, message, pending, retry }: Props) {
  return (
    <div className="panel-retry">
      <span role="status">{pending ? `正在重新加载${label}…` : message ?? `${label}暂时无法加载。`}</span>
      <button className="workspace-button" disabled={pending} onClick={() => void retry()} type="button">
        重新加载{label}
      </button>
    </div>
  );
}
