import { Routes, Route } from 'react-router-dom'
import AppLayout from './layouts/AppLayout'
import Home from './pages/Home'
import Campaigns from './pages/Campaigns'
import NewCampaign from './pages/NewCampaign'
import CampaignDetail from './pages/CampaignDetail'
import { ConfirmLinkPage, LoginPage, RegistrationPage, RequestLinkPage } from './pages/Account'
import { BusinessesPage, RequireBusiness, RequireEditor, RequireSession } from './layouts/Workspace'
import { resetPasswordPath, verifyEmailPath } from './utils/accountLink'

export default function App() {
  return (
    <Routes>
      <Route element={<AppLayout />}>
        <Route path="/" element={<Home />} />
        <Route path="/login" element={<LoginPage />} />
        <Route path="/register" element={<RegistrationPage />} />
        <Route path="/request-verification" element={<RequestLinkPage action="verification/request" />} />
        <Route path="/forgot-password" element={<RequestLinkPage action="password-reset/request" />} />
        <Route path={verifyEmailPath} element={<ConfirmLinkPage key="verify" reset={false} />} />
        <Route path={resetPasswordPath} element={<ConfirmLinkPage key="reset" reset />} />
        <Route element={<RequireSession />}>
          <Route path="/businesses" element={<BusinessesPage />} />
          <Route element={<RequireBusiness />}>
            <Route path="/campaigns" element={<Campaigns />} />
            <Route path="/campaigns/:campaignId" element={<CampaignDetail />} />
            <Route element={<RequireEditor />}>
              <Route path="/campaigns/new" element={<NewCampaign />} />
            </Route>
          </Route>
        </Route>
      </Route>
    </Routes>
  )
}
