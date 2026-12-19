import { useEffect, useLayoutEffect, useRef } from 'react';
import { toast } from '@heroui/react';
import { toastTitle } from './read-toast';

export type NoticeTone = 'default' | 'success' | 'warning' | 'danger';

interface NoticeAction {
  label: string;
  onPress: () => void;
  disabled?: boolean;
}

interface NoticeToastProps {
  source: string;
  title?: string | null;
  description?: string | null;
  tone?: NoticeTone;
  timeout?: number;
  action?: NoticeAction;
}

export function NoticeToast({ source, title, description, tone = 'default', timeout, action }: NoticeToastProps) {
  const id = useRef<string | undefined>(undefined);
  const previousSource = useRef(source);
  const currentAction = useRef(action);
  useLayoutEffect(() => {
    currentAction.current = action;
  }, [action]);
  const hasAction = Boolean(action);
  const actionLabel = action?.label;
  const actionDisabled = action?.disabled;
  useEffect(() => {
    if (!title) {
      if (id.current) toast.close(id.current);
      id.current = undefined;
      previousSource.current = source;
      return;
    }
    const options = {
      description: description || undefined,
      timeout: timeout ?? (tone === 'success' ? 4000 : 6000),
      actionProps: hasAction ? {
        children: actionLabel,
        isDisabled: actionDisabled,
        onPress: () => { if (!currentAction.current?.disabled) currentAction.current?.onPress(); },
      } : undefined,
    };
    if (id.current && previousSource.current === source) {
      id.current = toast.update(id.current, toastTitle(title), {
        ...options,
        variant: tone,
      });
    } else {
      if (id.current) toast.close(id.current);
      const show = tone === 'success' ? toast.success : tone === 'warning' ? toast.warning : tone === 'danger' ? toast.danger : toast;
      id.current = show(toastTitle(title), options);
    }
    previousSource.current = source;
  }, [source, title, description, tone, timeout, hasAction, actionLabel, actionDisabled]);
  useEffect(() => () => {
    if (id.current) toast.close(id.current);
    id.current = undefined;
  }, []);
  return null;
}
