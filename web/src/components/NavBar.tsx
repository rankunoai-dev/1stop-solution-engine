import { Link, useLocation } from 'react-router-dom'
import { useAuth } from '../hooks/useAuth'

export function NavBar() {
  const { user, logout } = useAuth()
  const location = useLocation()

  const isActive = (path: string) => location.pathname.startsWith(path)

  const isAdminTabActive = ['/admin/users', '/admin/spend', '/admin/jobs', '/admin/sync'].some(isActive)

  return (
    <nav className="navbar">
      <div className="navbar-brand">
        <Link to="/chat" className="navbar-logo">
          1Stop
        </Link>
      </div>
      <div className="navbar-links">
        <Link
          to="/chat"
          className={`navbar-link${isActive('/chat') ? ' active' : ''}`}
        >
          Chat
        </Link>
        <Link
          to="/solve"
          className={`navbar-link${isActive('/solve') ? ' active' : ''}`}
        >
          Solve a problem
        </Link>
        <Link
          to="/tools"
          className={`navbar-link${isActive('/tools') ? ' active' : ''}`}
        >
          Tools
        </Link>
        {user?.role === 'admin' && (
          <>
            <Link
              to="/admin/users"
              className={`navbar-link${isAdminTabActive ? ' active' : ''}`}
            >
              Admin
            </Link>
            <Link
              to="/admin/cards"
              className={`navbar-link${isActive('/admin/cards') ? ' active' : ''}`}
            >
              Cards
            </Link>
            <Link
              to="/admin/quarantine"
              className={`navbar-link${isActive('/admin/quarantine') ? ' active' : ''}`}
            >
              Quarantine
            </Link>
            <Link
              to="/admin/audit"
              className={`navbar-link${isActive('/admin/audit') ? ' active' : ''}`}
            >
              Audit
            </Link>
          </>
        )}
        <button
          type="button"
          className="navbar-logout"
          onClick={() => { void logout() }}
        >
          Logout
        </button>
      </div>
    </nav>
  )
}
