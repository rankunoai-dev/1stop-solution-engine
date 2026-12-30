import { BrowserRouter as Router, Routes, Route, Navigate } from 'react-router-dom'
import { AuthProvider } from './hooks/useAuth'
import { ProtectedRoute } from './components/ProtectedRoute'
import { AdminRoute } from './components/AdminRoute'
import { LoginPage } from './pages/LoginPage'
import { ChatPage } from './pages/ChatPage'
import { SolvePage } from './pages/SolvePage'
import { ToolsPage } from './pages/ToolsPage'
import { ToolDetailPage } from './pages/ToolDetailPage'
import { AdminUsersPage } from './pages/admin/AdminUsersPage'
import { AdminSpendPage } from './pages/admin/AdminSpendPage'
import { AdminJobsPage } from './pages/admin/AdminJobsPage'
import { AdminSyncPage } from './pages/admin/AdminSyncPage'
import { AdminCardsPage } from './pages/admin/AdminCardsPage'
import { AdminCardReviewPage } from './pages/admin/AdminCardReviewPage'
import { AdminHandoverPage } from './pages/admin/AdminHandoverPage'
import AdminQuarantinePage from './pages/admin/AdminQuarantinePage'
import AdminAuditPage from './pages/admin/AdminAuditPage'

export function App() {
  return (
    <AuthProvider>
      <Router>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route
            path="/chat"
            element={
              <ProtectedRoute>
                <ChatPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/solve"
            element={
              <ProtectedRoute>
                <SolvePage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/tools"
            element={
              <ProtectedRoute>
                <ToolsPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/tools/:id"
            element={
              <ProtectedRoute>
                <ToolDetailPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/admin/users"
            element={
              <AdminRoute>
                <AdminUsersPage />
              </AdminRoute>
            }
          />
          <Route
            path="/admin/spend"
            element={
              <AdminRoute>
                <AdminSpendPage />
              </AdminRoute>
            }
          />
          <Route
            path="/admin/jobs"
            element={
              <AdminRoute>
                <AdminJobsPage />
              </AdminRoute>
            }
          />
          <Route
            path="/admin/sync"
            element={
              <AdminRoute>
                <AdminSyncPage />
              </AdminRoute>
            }
          />
          <Route
            path="/admin/cards"
            element={
              <AdminRoute>
                <AdminCardsPage />
              </AdminRoute>
            }
          />
          <Route
            path="/admin/cards/:toolId"
            element={
              <AdminRoute>
                <AdminCardReviewPage />
              </AdminRoute>
            }
          />
          <Route
            path="/admin/cards/:toolId/handover"
            element={
              <AdminRoute>
                <AdminHandoverPage />
              </AdminRoute>
            }
          />
          <Route
            path="/admin/quarantine"
            element={
              <AdminRoute>
                <AdminQuarantinePage />
              </AdminRoute>
            }
          />
          <Route
            path="/admin/audit"
            element={
              <AdminRoute>
                <AdminAuditPage />
              </AdminRoute>
            }
          />
          <Route path="/" element={<Navigate to="/chat" replace />} />
        </Routes>
      </Router>
    </AuthProvider>
  )
}
