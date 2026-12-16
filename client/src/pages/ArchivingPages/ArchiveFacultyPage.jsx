import FacultyArchivePanel from "./FacultyArchivePanel";

// Faculty have no Archive or Alumni action: their service status decides login
// (only In Service and On Lien keep it). Students still use ArchivePanel.
const ArchiveFacultyPage = () => <FacultyArchivePanel />;

export default ArchiveFacultyPage;
