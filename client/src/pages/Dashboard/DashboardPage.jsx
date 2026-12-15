import { Card, Container, Group, SimpleGrid, Text, ThemeIcon, UnstyledButton } from "@mantine/core";
import { useNavigate } from "react-router-dom";
import { FaArchive, FaBook, FaClone, FaHdd, FaLayerGroup, FaUserAlt } from "react-icons/fa";
import PageHeader from "../../components/PageHeader/PageHeader";

const CARDS = [
  { label: "User Directory", desc: "Search students, faculty and staff.", icon: FaBook, to: "/UserDirectory", color: "blue" },
  { label: "Upcoming Batches", desc: "Admit and manage UG, PG and PhD batches.", icon: FaLayerGroup, to: "/UpcomingBatches", color: "indigo" },
  { label: "User Management", desc: "Add faculty and staff, reset passwords.", icon: FaUserAlt, to: "/UserManagement/CreateFaculty", color: "teal" },
  { label: "Role Management", desc: "Create roles, set module access and assign user roles.", icon: FaClone, to: "/RoleManagement/ManageRoleAccess", color: "grape" },
  { label: "Archive Management", desc: "Archive students and faculty records.", icon: FaArchive, to: "/archive/students", color: "orange" },
  { label: "Backup Management", desc: "Backups, restores and schedules.", icon: FaHdd, to: "/backups", color: "red" },
];

const DashboardPage = () => {
  const navigate = useNavigate();

  return (
    <Container size="xl">
      <PageHeader title="Dashboard" subtitle="Fusion System Administrator — PDPM IIITDM Jabalpur" />
      <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="lg">
        {CARDS.map((card) => (
          <UnstyledButton key={card.label} onClick={() => navigate(card.to)}>
            <Card padding="lg" h="100%">
              <Group align="flex-start" wrap="nowrap">
                <ThemeIcon size={46} radius="md" variant="light" color={card.color}>
                  <card.icon size={20} />
                </ThemeIcon>
                <div>
                  <Text fw={600}>{card.label}</Text>
                  <Text size="sm" c="dimmed">
                    {card.desc}
                  </Text>
                </div>
              </Group>
            </Card>
          </UnstyledButton>
        ))}
      </SimpleGrid>
    </Container>
  );
};

export default DashboardPage;
