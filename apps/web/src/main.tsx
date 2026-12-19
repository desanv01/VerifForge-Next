import React from 'react'
import ReactDOM from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { App } from './App'
import { RecordedWorkbench } from './RecordedWorkbench'
import './styles.css'

const client = new QueryClient({ defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: true }, mutations: { retry: false } } })
const recorded = document.querySelector('meta[name="veriforge-profile"]')?.getAttribute('content') === 'recorded'
ReactDOM.createRoot(document.getElementById('root')!).render(<React.StrictMode>
  {recorded ? <RecordedWorkbench /> : <QueryClientProvider client={client}><App /></QueryClientProvider>}
</React.StrictMode>)
