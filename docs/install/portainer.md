# Install with Portainer

Portainer on a Linux Docker host can deploy OllyPXE as a stack in a few clicks.

**Contents**

<!-- toc -->
- [Before you start](#before-you-start)
- [Option 1: App template (one click)](#option-1-app-template-one-click)
- [Option 2: Paste the compose file](#option-2-paste-the-compose-file)
- [First start](#first-start)
- [Upgrade](#upgrade)
<!-- tocstop -->

## Before you start

- Portainer must manage a **standalone Linux Docker host** (an "Environment" of type Docker). Swarm and Kubernetes environments do not support host networking, which PXE needs. Docker Desktop on Windows or macOS cannot do this either; use a [Linux virtual machine](windows.md).

## Option 1: App template (one click)

1. In Portainer go to **Settings**, then **App Templates**, and set the URL to:

   ```
   https://raw.githubusercontent.com/daniellog/OllyPXE/main/packaging/portainer/templates.json
   ```

2. Open **App Templates**, choose **OllyPXE**, answer the two questions (you can leave the address empty) and click **Deploy the stack**.

## Option 2: Paste the compose file

1. **Stacks**, then **Add stack**, name it `olly-pxe`.
2. Choose **Web editor** and paste the contents of [docker-compose.yml](../../docker-compose.yml), or choose **Repository** with URL `https://github.com/daniellog/OllyPXE`, reference `refs/heads/main` and compose path `docker-compose.yml`.
3. Optionally add environment variables (for example `OLLY_PXE_PROXY_DHCP` = `on`). All are optional; see [the Docker guide](docker.md#options).
4. Click **Deploy the stack**.

## First start

1. Open **Containers**, click `olly-pxe`, then **Logs**, and find the line starting `Setup code`.
2. Open `http://<docker host address>:16001/`, enter the code and create your administrator account.
3. Open **Network setup** in the menu and follow it.
4. Tell your network about the boot server: see [Telling computers where to boot](../../README.md#telling-computers-where-to-boot).

## Upgrade

Open the stack and click **Update the stack** with **Re-pull image** switched on. Your data is kept in the stack's volumes.

Problems? See [Troubleshooting](../troubleshooting.md).
