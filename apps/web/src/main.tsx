import React from 'react'
import ReactDOM from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { App } from './App'
import { RecordedWorkbench } from './RecordedWorkbench'
import './styles.css'
import { FifoWorkbench } from './workbench/execution/Workbench'
import { ArithmeticWorkbench } from './workbench/arithmetic/Workbench'
import { AxiLiteWorkbench } from './workbench/axi_lite/Workbench'
import { GuidedWorkbench } from './workbench/guided/Workbench'
import { RiscvWorkbench } from './workbench/riscv/Workbench'
import { FirmwareWorkbench } from './workbench/firmware/Workbench'
import { PreservationWorkbench } from './workbench/preservation/Workbench'
import { RecoveryWorkbench } from './workbench/recovery/Workbench'
import { VivadoWorkbench } from './workbench/vivado/Workbench'

const client = new QueryClient({ defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: true }, mutations: { retry: false } } })
const markers = document.querySelectorAll<HTMLMetaElement>('meta[name="veriforge-profile"]')
const profile = markers.length === 1 ? markers[0].content :
  document.querySelector('meta[name^="veriforge-"]') ? 'unknown' : undefined
ReactDOM.createRoot(document.getElementById('root')!).render(<React.StrictMode>
  {profile === 'preservation' && location.pathname === '/preservation' ? <PreservationWorkbench /> :
    profile === 'vivado' && location.pathname === '/' ? <VivadoWorkbench /> :
    profile === 'recovery' && location.pathname === '/' ? <RecoveryWorkbench /> :
    profile === 'firmware' ? <FirmwareWorkbench /> : profile === 'riscv' ? <RiscvWorkbench /> :
    profile === 'guided' ? <GuidedWorkbench /> : profile === 'axi_lite' ? <AxiLiteWorkbench /> : profile === 'arithmetic' ? <ArithmeticWorkbench /> : profile === 'fifo' ? <FifoWorkbench /> : profile === 'recorded' ? <RecordedWorkbench /> :
    profile !== undefined ? <main role="alert">Unrecognized workspace profile. Reopen the application from the Windows launcher.</main> :
    <QueryClientProvider client={client}><App /></QueryClientProvider>}
</React.StrictMode>)
