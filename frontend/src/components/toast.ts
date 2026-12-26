import { createContext, use } from 'react';

export type ToastTone = 'success' | 'danger';
export type ShowToast = (message: string, tone?: ToastTone) => void;

export const ToastContext = createContext<ShowToast>(() => {
  throw new Error('useToast needs a ToastProvider');
});

export const useToast = () => use(ToastContext);
