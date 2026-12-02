import { useEffect, useState } from "react";
import type { ComponentProps } from "react";
import { useTranslation } from "react-i18next";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { FolderPlus, Pencil, Plus, Tags, Trash2, X } from "lucide-react";
import { DeviceTable } from "@gateway/components";
import { Button, IconButton } from "@gateway/ui";
import { api, type Device, type DeviceGroup } from "@gateway/generated/client";

type Dialog = "create" | "edit" | "assign" | null;

const labels = {
  en: {
    groups: "Device groups", create: "New group", createTitle: "Create a device group",
    name: "Group name", description: "Description (optional)", save: "Save changes", createAction: "Create group",
    cancel: "Cancel", close: "Close", manage: "Assign groups", members: "Assigned groups",
    edit: "Edit group", delete: "Delete group", removeConfirm: "Delete this group? Devices will not be deleted.",
    empty: "No groups yet. Create a group to organize your virtual machines.",
    noMembership: "This device is not assigned to any group.", noGroups: "Create a group to get started.",
    hint: "Devices can belong to multiple groups. Changes are saved immediately.",
    loading: "Loading groups…", unavailable: "Could not load groups. Group editing is unavailable.",
    error: "Group operation failed", device: "Device", groupCount: "groups", devicesCount: "devices",
  },
  ru: {
    groups: "Группы устройств", create: "Новая группа", createTitle: "Создать группу устройств",
    name: "Название группы", description: "Описание (необязательно)", save: "Сохранить", createAction: "Создать",
    cancel: "Отмена", close: "Закрыть", manage: "Назначить группы", members: "Группы устройства",
    edit: "Изменить группу", delete: "Удалить группу", removeConfirm: "Удалить группу? Сами устройства останутся.",
    empty: "Групп пока нет. Создайте группу для организации виртуальных машин.",
    noMembership: "Устройство пока не входит ни в одну группу.", noGroups: "Сначала создайте группу.",
    hint: "Одно устройство может входить в несколько групп. Изменения сохраняются сразу.",
    loading: "Загрузка групп…", unavailable: "Не удалось загрузить группы. Редактирование недоступно.",
    error: "Ошибка изменения группы", device: "Устройство", groupCount: "групп", devicesCount: "устройств",
  },
};

export function DeviceGroupsPanel({
  devices,
  tableProps,
}: {
  devices: Device[];
  tableProps: ComponentProps<typeof DeviceTable>;
}) {
  const { i18n } = useTranslation();
  const t = labels[i18n.resolvedLanguage === "ru" ? "ru" : "en"];
  const queryClient = useQueryClient();
  const groupsQuery = useQuery({ queryKey: ["deviceGroups"], queryFn: api.deviceGroups });
  const groups: DeviceGroup[] = Array.isArray(groupsQuery.data) ? groupsQuery.data : [];
  const [dialog, setDialog] = useState<Dialog>(null);
  const [groupId, setGroupId] = useState("");
  const [deviceId, setDeviceId] = useState("");
  const [assignedGroupIds, setAssignedGroupIds] = useState<string[]>([]);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const activeDevice = devices.find((device) => device.id === deviceId);
  const activeGroup = groups.find((group) => group.id === groupId);

  function close() {
    if (busy) return;
    setDialog(null);
    setError("");
    setConfirmDelete(false);
  }

  useEffect(() => {
    if (!dialog) return;
    const onEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) {
        setDialog(null);
        setError("");
        setConfirmDelete(false);
      }
    };
    document.addEventListener("keydown", onEscape);
    return () => document.removeEventListener("keydown", onEscape);
  }, [dialog, busy]);

  async function apply(change: () => Promise<unknown>, onDone?: () => void, onError?: () => void) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await change();
      await queryClient.invalidateQueries({ queryKey: ["deviceGroups"] });
      onDone?.();
    } catch (cause) {
      onError?.();
      setError(cause instanceof Error ? cause.message : t.error);
      // A multi-step create-and-assign may have already created the group.
      void queryClient.invalidateQueries({ queryKey: ["deviceGroups"] });
    } finally {
      setBusy(false);
    }
  }

  function startCreate(assignDeviceId = "") {
    setDeviceId(assignDeviceId);
    setGroupId("");
    setName("");
    setDescription("");
    setError("");
    setDialog("create");
  }

  function startEdit(id: string) {
    const group = groups.find((item) => item.id === id);
    if (!group) return;
    setGroupId(id);
    setName(group.name);
    setDescription(group.description ?? "");
    setError("");
    setConfirmDelete(false);
    setDialog("edit");
  }

  function startAssign(id: string) {
    setAssignedGroupIds(groups.filter((group) => group.device_ids.includes(id)).map((group) => group.id));
    setDeviceId(id);
    setGroupId("");
    setError("");
    setDialog("assign");
  }

  function submitGroup(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed || busy) return;
    if (dialog === "create") {
      void apply(async () => {
        const group = await api.createDeviceGroup({ name: trimmed, description: description.trim() });
        if (deviceId) await api.replaceDeviceGroupMembers(group.id, [deviceId]);
      }, () => setDialog(null));
    } else if (dialog === "edit" && activeGroup) {
      void apply(() => api.updateDeviceGroup(activeGroup.id, { name: trimmed, description: description.trim() }), () => setDialog(null));
    }
  }

  function toggleMembership(group: DeviceGroup, checked: boolean) {
    if (!activeDevice) return;
    const next = checked
      ? Array.from(new Set([...group.device_ids, activeDevice.id]))
      : group.device_ids.filter((id) => id !== activeDevice.id);
    const previous = assignedGroupIds;
    setAssignedGroupIds((current) => checked
      ? Array.from(new Set([...current, group.id]))
      : current.filter((id) => id !== group.id));
    void apply(() => api.replaceDeviceGroupMembers(group.id, next), undefined, () => setAssignedGroupIds(previous));
  }

  return (
    <>
      <DeviceTable
        {...tableProps}
        groups={groups}
        groupsLoading={groupsQuery.isLoading}
        groupsUnavailable={groupsQuery.isError}
        onCreateGroup={groupsQuery.isError ? undefined : () => startCreate()}
        onRefresh={() => {
          void queryClient.invalidateQueries({ queryKey: ["devices"] });
          void queryClient.invalidateQueries({ queryKey: ["deviceGroups"] });
        }}
        onEditGroup={startEdit}
        onManageDeviceGroups={startAssign}
      />
      {groupsQuery.isError ? <p className="device-groups-error" role="alert">{t.unavailable}</p> : null}
      {dialog ? (
        <div className="modal-backdrop device-groups-backdrop" onMouseDown={(event) => {
          if (event.target === event.currentTarget) close();
        }}>
          <section aria-labelledby="device-groups-dialog-title" aria-modal="true" className="device-groups-dialog" role="dialog">
            <header className="device-groups-dialog-header">
              <div className="device-groups-dialog-heading">
                <span className="device-groups-dialog-icon">{dialog === "assign" ? <Tags size={20} /> : <FolderPlus size={20} />}</span>
                <div>
                  <h2 id="device-groups-dialog-title">{dialog === "create" ? t.createTitle : dialog === "edit" ? t.edit : t.manage}</h2>
                  {dialog === "assign" && activeDevice ? <p>{activeDevice.name} · {activeDevice.username}@{activeDevice.host}</p> : null}
                </div>
              </div>
              <IconButton aria-label={t.close} disabled={busy} onClick={close} type="button"><X size={18} /></IconButton>
            </header>
            {dialog === "assign" ? (
              <div className="device-groups-dialog-body">
                <p className="device-groups-muted">{t.hint}</p>
                <div className="device-groups-membership-list">
                  {groups.length === 0 ? <p className="device-groups-muted">{t.noGroups}</p> : groups.map((group) => (
                    <label className="device-groups-membership" key={group.id}>
                      <input
                        aria-label={group.name}
                        checked={assignedGroupIds.includes(group.id)}
                        disabled={busy || groupsQuery.isError}
                        onChange={(event) => toggleMembership(group, event.target.checked)}
                        type="checkbox"
                      />
                      <span className="device-groups-membership-copy">
                        <strong>{group.name}</strong>
                        {group.description ? <small>{group.description}</small> : null}
                      </span>
                      <small>{group.device_ids.length}</small>
                    </label>
                  ))}
                </div>
                {groups.length > 0 && assignedGroupIds.length === 0 ? (
                  <p className="device-groups-muted">{t.noMembership}</p>
                ) : null}
                <Button disabled={busy} onClick={() => startCreate(deviceId)} type="button"><Plus size={16} />{t.create}</Button>
              </div>
            ) : (
              <form className="device-groups-dialog-body" onSubmit={submitGroup}>
                <label className="device-groups-field">
                  <span>{t.name}</span>
                  <input autoFocus maxLength={160} onChange={(event) => setName(event.target.value)} required value={name} />
                </label>
                <label className="device-groups-field">
                  <span>{t.description}</span>
                  <textarea maxLength={1000} onChange={(event) => setDescription(event.target.value)} rows={3} value={description} />
                </label>
                {dialog === "edit" && activeGroup ? (
                  <div className="device-groups-edit-info">
                    <Tags size={15} /> {activeGroup.device_ids.length} {t.devicesCount}
                  </div>
                ) : null}
                <div className="device-groups-dialog-actions">
                  {dialog === "edit" && activeGroup ? (
                    <Button className="device-groups-delete" disabled={busy} onClick={() => {
                      if (!confirmDelete) { setConfirmDelete(true); return; }
                      void apply(() => api.deleteDeviceGroup(activeGroup.id), () => setDialog(null));
                    }} type="button" variant={confirmDelete ? "danger" : "default"}>
                      <Trash2 size={16} /> {confirmDelete ? t.removeConfirm : t.delete}
                    </Button>
                  ) : null}
                  <span className="spacer" />
                  <Button disabled={busy} onClick={close} type="button">{t.cancel}</Button>
                  <Button disabled={busy || !name.trim()} type="submit" variant="solid">
                    {dialog === "create" ? <FolderPlus size={16} /> : <Pencil size={16} />}
                    {dialog === "create" ? t.createAction : t.save}
                  </Button>
                </div>
              </form>
            )}
            {error ? <p className="device-groups-error" role="alert">{error}</p> : null}
          </section>
        </div>
      ) : null}
    </>
  );
}
