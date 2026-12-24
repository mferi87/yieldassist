import { Routes, Route, Navigate } from 'react-router-dom'
import { useAuthStore } from './store/authStore'
import Layout from './components/Layout'
import LoginPage from './pages/LoginPage'
import RegisterPage from './pages/RegisterPage'
import GardensPage from './pages/GardensPage'
import OverviewPage from './pages/OverviewPage'
import BedsPage from './pages/BedsPage'
import CropsPage from './pages/CropsPage'
import AdminPage from './pages/AdminPage'
import HubsPage from './pages/HubsPage'
import ZigbeeDevicesPage from './pages/ZigbeeDevicesPage'
import AutomationEditor from './pages/AutomationEditor'

function AuthLoading() {
    return (
        <div className="min-h-screen flex items-center justify-center bg-gray-50 dark:bg-gray-900 text-gray-500 dark:text-gray-400">
            Loading...
        </div>
    )
}

function PrivateRoute({ children }: { children: React.ReactNode }) {
    const { isAuthenticated, _hasHydrated } = useAuthStore()
    if (!_hasHydrated) return <AuthLoading />
    return isAuthenticated ? <>{children}</> : <Navigate to="/login" replace />
}

function AdminRoute({ children }: { children: React.ReactNode }) {
    const { isAuthenticated, user, _hasHydrated } = useAuthStore()
    if (!_hasHydrated) return <AuthLoading />
    if (!isAuthenticated) return <Navigate to="/login" replace />
    if (!user?.is_global_admin) return <Navigate to="/" replace />
    return <>{children}</>
}

function App() {
    return (
        <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route path="/register" element={<RegisterPage />} />
            <Route
                path="/"
                element={
                    <PrivateRoute>
                        <Layout />
                    </PrivateRoute>
                }
            >
                <Route index element={<GardensPage />} />
                <Route path="hubs" element={<AdminRoute><HubsPage /></AdminRoute>} />
                <Route path="hubs/:hubId/devices" element={<AdminRoute><ZigbeeDevicesPage /></AdminRoute>} />
                <Route path="hubs/:hubId/automations" element={<AdminRoute><AutomationEditor /></AdminRoute>} />
                <Route path="admin" element={<AdminRoute><AdminPage /></AdminRoute>} />
                <Route path="automations" element={<AdminRoute><AutomationEditor /></AdminRoute>} />
                <Route path="garden/:gardenId" element={<OverviewPage />} />
                <Route path="garden/:gardenId/beds" element={<BedsPage />} />
                <Route path="garden/:gardenId/crops" element={<CropsPage />} />
            </Route>
        </Routes>
    )
}

export default App
