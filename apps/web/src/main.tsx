import React from 'react'
import ReactDOM from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { App } from './App'
import { RecordedWorkbench } from './RecordedWorkbench'
import './styles.css'
import { FifoWorkbench } from './workbench/execution/Workbench'
import { ArithmeticWorkbench } from './workbench/arithmetic/Workbench'

const client = new QueryClient({ defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: true }, mutations: { retry: false } } })
const profile = document.querySelector('meta[name="veriforge-profile"]')?.getAttribute('content')
ReactDOM.createRoot(document.getElementById('root')!).render(<React.StrictMode>
  {profile === 'arithmetic' ? <ArithmeticWorkbench /> : profile === 'fifo' ? <FifoWorkbench /> : profile === 'recorded' ? <RecordedWorkbench /> :
    <QueryClientProvider client={client}><App /></QueryClientProvider>}
</React.StrictMode>)
