import { useCallback, useState } from "react";
import { Dashboard } from "./components/dashboard/Dashboard";
import { LiveDashboard } from "./components/dashboard/LiveDashboard";

// The earlier multi-page shell was removed; it remains in Git history (commit f4bd0ee9, frontend/src/App.tsx).
function App() {
  const [view, setView] = useState<"recorded" | "live">("recorded");
  // Each view hands over to the other when the backend is running the other kind of session.
  const showLive = useCallback(() => setView("live"), []);
  const showRecorded = useCallback(() => setView("recorded"), []);
  const modeSwitch = (
    <div className="modes" role="group" aria-label="Mode">
      <button type="button" aria-pressed={view === "recorded"} onClick={showRecorded}>Recorded data</button>
      <button type="button" aria-pressed={view === "live"} onClick={showLive}>Live sensors</button>
    </div>
  );
  return view === "live"
    ? <LiveDashboard modeSwitch={modeSwitch} onRecordedSession={showRecorded} />
    : <Dashboard modeSwitch={modeSwitch} onLiveSession={showLive} />;
}

export default App;
