import { UserIcon, GroupIcon, BotIcon, ClockIcon, TrendIcon, PulseIcon, EventIcon, CalendarIcon, ShopIcon, TagIcon, TicketIcon, SidebarToggleIcon, SettingsIcon } from './Icons'

export default function Sidebar() {
  return (
    <aside className="sidebar" id="sidebar">
      <div className="sidebar-ornament top" />

      <button className="sidebar-toggle" id="sidebarToggle" title="Toggle sidebar">
        <SidebarToggleIcon />
      </button>

      <nav className="sidebar-nav">
        <div className="nav-section">
          <span className="nav-section-label">General</span>
          <ul>
            <li>
              <a href="#" className="nav-item active" data-panel="player">
                <span className="nav-icon"><UserIcon /></span>
                <span className="nav-label">Player Stats</span>
              </a>
            </li>
            <li>
              <a href="#" className="nav-item" data-panel="guild">
                <span className="nav-icon"><GroupIcon /></span>
                <span className="nav-label">Guild Stats</span>
              </a>
            </li>
            <li>
              <a href="#" className="nav-item" data-panel="bot">
                <span className="nav-icon"><BotIcon /></span>
                <span className="nav-label">Bot Panel</span>
              </a>
            </li>
            <li>
              <a href="#" className="nav-item" data-panel="events">
                <span className="nav-icon"><CalendarIcon /></span>
                <span className="nav-label">Events</span>
              </a>
            </li>
            <li id="shopNavItem">
              <a href="#" className="nav-item" data-panel="shop">
                <span className="nav-icon"><ShopIcon /></span>
                <span className="nav-label">Shop</span>
              </a>
            </li>
            <li id="questsNavItem" style={{ display: 'none' }}>
              <a href="#" className="nav-item" data-panel="quests">
                <span className="nav-icon"><TicketIcon /></span>
                <span className="nav-label">Quest Board</span>
              </a>
            </li>
            <li id="creatorStudioNavItem" style={{ display: 'none' }}>
              <a href="#" className="nav-item" data-panel="creator-studio">
                <span className="nav-icon"><TagIcon /></span>
                <span className="nav-label">Creator Studio</span>
              </a>
            </li>
          </ul>
        </div>


        {/* Management section, hidden until logged in */}
        <div className="nav-section" id="manageSection" style={{ display: 'none' }}>
          <span className="nav-section-label">Management</span>
          <ul>
            <li id="applicationsNavItem" style={{ display: 'none' }}>
              <a href="#" className="nav-item" data-panel="applications">
                <span className="nav-icon"><TicketIcon /></span>
                <span className="nav-label">Applications</span>
              </a>
            </li>
            <li>
              <a href="#" className="nav-item" data-panel="inactivity">
                <span className="nav-icon"><ClockIcon /></span>
                <span className="nav-label">Inactivity</span>
              </a>
            </li>
            <li>
              <a href="#" className="nav-item" data-panel="promotions">
                <span className="nav-icon"><TrendIcon /></span>
                <span className="nav-label">Promotions</span>
              </a>
            </li>
            <li>
              <a href="#" className="nav-item" data-panel="guild-health">
                <span className="nav-icon"><PulseIcon /></span>
                <span className="nav-label">Guild Health</span>
              </a>
            </li>
            <li>
              <a href="#" className="nav-item" data-panel="events-manage">
                <span className="nav-icon"><EventIcon /></span>
                <span className="nav-label">Manage Events</span>
              </a>
            </li>
            <li id="shopAdminNavItem" style={{ display: 'none' }}>
              <a href="#" className="nav-item" data-panel="shop-admin">
                <span className="nav-icon"><ShopIcon /></span>
                <span className="nav-label">Manage Shop</span>
              </a>
            </li>
            <li id="questsAdminNavItem" style={{ display: 'none' }}>
              <a href="#" className="nav-item" data-panel="quests-admin">
                <span className="nav-icon"><TicketIcon /></span>
                <span className="nav-label">Manage Quests</span>
              </a>
            </li>
            <li id="guildInfoNavItem" style={{ display: 'none' }}>
              <a href="#" className="nav-item" data-panel="guild-info">
                <span className="nav-icon"><TicketIcon /></span>
                <span className="nav-label">Guild Info</span>
              </a>
            </li>
          </ul>
        </div>
      </nav>

      <div className="sidebar-bottom">
        <div className="sidebar-ornament bottom" />
        <button className="nav-item sidebar-settings-btn" id="settingsBtn" title="Settings">
          <span className="nav-icon"><SettingsIcon /></span>
          <span className="nav-label">Settings</span>
        </button>
      </div>
    </aside>
  )
}
