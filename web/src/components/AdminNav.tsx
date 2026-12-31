import { Link, useLocation } from 'react-router-dom'

const ADMIN_TABS = [
  { to: '/admin/users', label: 'Users' },
  { to: '/admin/spend', label: 'Spend' },
  { to: '/admin/jobs', label: 'Jobs' },
  { to: '/admin/sync', label: 'Sources' },
] as const

export function AdminNav() {
  const location = useLocation()
  return (
    <nav className="admin-nav">
      {ADMIN_TABS.map((tab) => (
        <Link
          key={tab.to}
          to={tab.to}
          className={`admin-nav__link${location.pathname === tab.to ? ' active' : ''}`}
        >
          {tab.label}
        </Link>
      ))}
    </nav>
  )
}
