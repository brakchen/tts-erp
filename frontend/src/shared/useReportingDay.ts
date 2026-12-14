import { useEffect, useState } from 'react';
import { reportingDate, shiftDay } from './reporting-time';

export function useReportingDay() {
  const [day, setDay] = useState(() => reportingDate(new Date()));
  useEffect(() => {
    const refresh = () => setDay(reportingDate(new Date()));
    const midnight = Date.parse(shiftDay(day, 1) + 'T00:00:00+07:00');
    const timer = window.setTimeout(refresh, Math.max(0, midnight - Date.now()) + 50);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [day]);
  return day;
}
