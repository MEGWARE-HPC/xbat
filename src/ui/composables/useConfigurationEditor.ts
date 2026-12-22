import { ref, computed, type Ref, type ComputedRef } from "vue";

import {
    HOME_FOLDER_LABEL,
    buildConfigurationFolderPathMap,
    findUserHomeTree,
    type ConfigurationFolderNode
} from "./useConfigurationFolderPaths";

type TreeNode = ConfigurationFolderNode;

type EditorState = {
    currentEdit: string;
    selectedEdit: string[];
    showCloseDialog: boolean;
};

type ConfigurationCacheValue = {
    configuration?: Record<string, any>;
    misc?: { owner?: string };
};

type UseConfigurationEditorParams = {
    state: EditorState;
    form: Ref<Record<string, any>>;
    defaultForm: Record<string, any>;
    configurationCache: Ref<Record<string, ConfigurationCacheValue>>;
    formBeforeEdit: Ref<Record<string, Record<string, any>>>;
    currentEditNotYetSaved: ComputedRef<boolean>;
    folderTree: Ref<TreeNode[] | null | undefined>;
    userName: string;
    save: () => Promise<boolean>;
    resetForm: () => void;
};

export function useConfigurationEditor({
    state,
    form,
    defaultForm,
    configurationCache,
    formBeforeEdit,
    currentEditNotYetSaved,
    folderTree,
    userName,
    save,
    resetForm
}: UseConfigurationEditorParams) {
    const showFolderPickerDialog = ref(false);
    const editorFolderTree = ref<any[]>([]);

    const currentOwner = computed(() => {
        if (currentEditNotYetSaved.value) {
            return userName;
        }

        return (
            configurationCache.value[state.currentEdit]?.misc?.owner || userName
        );
    });

    const hasUnsavedChanges = computed(() => {
        const id = state.currentEdit;
        if (!id) return false;

        if (currentEditNotYetSaved.value) {
            const current = configurationCache.value[id]?.configuration || {};
            return JSON.stringify(current) !== JSON.stringify(defaultForm);
        }

        const original = formBeforeEdit.value[id];
        if (!original) return false;

        return JSON.stringify(form.value) !== JSON.stringify(original);
    });

    const closeEditor = () => {
        state.selectedEdit = [];
    };

    const discardAndClose = () => {
        resetForm();

        if (currentEditNotYetSaved.value && state.currentEdit) {
            delete configurationCache.value[state.currentEdit];
        }

        state.showCloseDialog = false;
        closeEditor();
    };

    const saveAndClose = async () => {
        const saved = await save();
        if (!saved) {
            return;
        }
        state.showCloseDialog = false;
        closeEditor();
    };

    const requestCloseEditor = () => {
        if (!state.currentEdit) {
            closeEditor();
            return;
        }

        if (!hasUnsavedChanges.value) {
            closeEditor();
            return;
        }

        state.showCloseDialog = true;
    };

    const folderPathById = computed(() =>
        buildConfigurationFolderPathMap(
            folderTree.value || [],
            currentOwner.value
        )
    );

    const editorFolderPath = computed(() => {
        const fid = String(form.value?.folderId || "");
        if (!fid) return "";
        return folderPathById.value.get(fid) || "";
    });

    const buildMoveTree = (
        nodes: TreeNode[] = [],
        parentPath = HOME_FOLDER_LABEL
    ) => {
        const result: any[] = [];

        for (const node of nodes || []) {
            if (!node?.id) continue;

            const currentPath = `${parentPath}/${node.name}`;

            result.push({
                id: String(node.id),
                name: node.name,
                path: currentPath,
                children: buildMoveTree(node.children || [], currentPath)
            });
        }

        return result;
    };

    const openFolderPicker = () => {
        const fullTree = folderTree.value || [];
        const ownerHome = findUserHomeTree(fullTree, currentOwner.value);

        if (!ownerHome) {
            editorFolderTree.value = [];
            showFolderPickerDialog.value = true;
            return;
        }

        editorFolderTree.value = [
            {
                id: String(ownerHome.id),
                name: HOME_FOLDER_LABEL,
                path: HOME_FOLDER_LABEL,
                children: buildMoveTree(
                    ownerHome.children || [],
                    HOME_FOLDER_LABEL
                )
            }
        ];

        showFolderPickerDialog.value = true;
    };

    const selectEditorFolder = (node: { id?: string; path?: string }) => {
        if (!node?.id) return;
        form.value.folderId = String(node.id);
        showFolderPickerDialog.value = false;
    };

    return {
        showFolderPickerDialog,
        editorFolderTree,
        editorFolderPath,

        hasUnsavedChanges,
        closeEditor,
        discardAndClose,
        saveAndClose,
        requestCloseEditor,

        openFolderPicker,
        selectEditorFolder
    };
}
