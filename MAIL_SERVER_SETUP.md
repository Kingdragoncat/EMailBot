# 📬 Mail Server Setup Guide

Complete guide to deploying docker-mailserver on Kubernetes for use with the Email Manager Discord Bot.

## Overview

This guide will help you deploy a production-ready email server using:
- **docker-mailserver** - Battle-tested mail server in a container
- **Kubernetes** - For deployment and scaling
- **Helm** (optional) - For easy configuration management

## Prerequisites

- Kubernetes cluster running (k3s, k8s, EKS, GKE, etc.)
- `kubectl` configured and working
- A domain name you control
- Access to DNS management for your domain
- Public IP address for your mail server

## Method 1: Using Helm Chart (Recommended)

### Step 1: Install Helm (if not already installed)

```bash
curl https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash
```

### Step 2: Deploy Mail Server

```bash
# Create namespace
kubectl create namespace mail

# Install the chart
helm install mailserver ./charts/mailserver \
  --namespace mail \
  --set domain=yourdomain.com \
  --set hostname=mail.yourdomain.com
```

### Step 3: Verify Deployment

```bash
# Check if pod is running
kubectl get pods -n mail

# Check services
kubectl get svc -n mail

# View logs
kubectl logs -n mail -l app.kubernetes.io/name=mailserver -f
```

## Method 2: Manual Kubernetes Deployment

### Step 1: Create Namespace

```bash
kubectl create namespace mail
```

### Step 2: Create Deployment

Save this as `mailserver-deployment.yaml`:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: mailserver
  namespace: mail
spec:
  replicas: 1
  selector:
    matchLabels:
      app: mailserver
  template:
    metadata:
      labels:
        app: mailserver
    spec:
      containers:
      - name: mailserver
        image: ghcr.io/docker-mailserver/docker-mailserver:latest
        ports:
        - containerPort: 25    # SMTP
        - containerPort: 587   # Submission
        - containerPort: 993   # IMAPS
        env:
        - name: ENABLE_SPAMASSASSIN
          value: "0"
        - name: ENABLE_CLAMAV
          value: "0"
        - name: ENABLE_FAIL2BAN
          value: "1"
        - name: ENABLE_OPENDKIM
          value: "1"
        - name: ONE_DIR
          value: "1"
        - name: DMS_DEBUG
          value: "0"
        - name: OVERRIDE_HOSTNAME
          value: "mail.yourdomain.com"
        volumeMounts:
        - name: mail-data
          mountPath: /var/mail
        - name: mail-state
          mountPath: /var/mail-state
        - name: config
          mountPath: /tmp/docker-mailserver
      volumes:
      - name: mail-data
        persistentVolumeClaim:
          claimName: mail-data
      - name: mail-state
        persistentVolumeClaim:
          claimName: mail-state
      - name: config
        emptyDir: {}
```

### Step 3: Create PersistentVolumeClaims

```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: mail-data
  namespace: mail
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 20Gi
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: mail-state
  namespace: mail
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 5Gi
```

### Step 4: Create Service

```yaml
apiVersion: v1
kind: Service
metadata:
  name: mailserver
  namespace: mail
spec:
  type: NodePort
  selector:
    app: mailserver
  ports:
  - name: smtp
    port: 25
    targetPort: 25
    nodePort: 30025
  - name: submission
    port: 587
    targetPort: 587
    nodePort: 30587
  - name: imaps
    port: 993
    targetPort: 993
    nodePort: 30993
```

### Step 5: Apply Configuration

```bash
kubectl apply -f mailserver-deployment.yaml
```

## Generate DKIM Keys

DKIM keys are required for email authentication:

```bash
# Get into the mail server pod
kubectl exec -n mail deployment/mailserver -it -- bash

# Generate DKIM key for your domain
setup config dkim domain yourdomain.com

# View the public key (add this to DNS)
cat /tmp/docker-mailserver/opendkim/keys/yourdomain.com/mail.txt

# Exit the pod
exit
```

## DNS Configuration

Add these records to your DNS:

### 1. A Record
```
Type: A
Name: mail
Value: YOUR_SERVER_PUBLIC_IP
TTL: 3600
```

### 2. MX Record
```
Type: MX
Name: @
Value: mail.yourdomain.com
Priority: 10
TTL: 3600
```

### 3. SPF Record
```
Type: TXT
Name: @
Value: v=spf1 mx a:mail.yourdomain.com ~all
TTL: 3600
```

### 4. DKIM Record
```
Type: TXT
Name: mail._domainkey
Value: (paste the key from mail.txt - see DKIM generation above)
TTL: 3600
```

### 5. DMARC Record
```
Type: TXT
Name: _dmarc
Value: v=DMARC1; p=quarantine; sp=quarantine; rua=mailto:dmarc@yourdomain.com
TTL: 3600
```

## Firewall Configuration

Open these ports on your server:

```bash
# SMTP (incoming mail)
sudo ufw allow 25/tcp

# Submission (sending mail)
sudo ufw allow 587/tcp

# IMAPS (reading mail)
sudo ufw allow 993/tcp
```

For NodePort services, also ensure the NodePort range is accessible.

## Create First Email Account

```bash
# Method 1: Via kubectl
kubectl exec -n mail deployment/mailserver -- \
  setup email add admin@yourdomain.com 'SecurePassword123!'

# Method 2: Via Discord bot (once bot is running)
/mail-add email:admin@yourdomain.com password:SecurePassword123!
```

## Verification

### Test SMTP

```bash
telnet mail.yourdomain.com 587
```

### Test IMAP

```bash
openssl s_client -connect mail.yourdomain.com:993
```

### Check Mail Logs

```bash
kubectl logs -n mail -l app=mailserver --tail=100 -f
```

### Send Test Email

```bash
echo "Test email body" | mail -s "Test Subject" test@gmail.com
```

## Troubleshooting

### Pod Won't Start

```bash
# Check pod status
kubectl describe pod -n mail -l app=mailserver

# Check logs
kubectl logs -n mail -l app=mailserver
```

### Cannot Send Email

1. Check if port 25 is blocked by your ISP
2. Verify SPF/DKIM/DMARC records
3. Check firewall rules
4. Review mail server logs

### Cannot Receive Email

1. Verify MX record points to correct server
2. Check firewall allows port 25
3. Ensure public IP is reachable
4. Review mail server logs

## Production Recommendations

### Resource Limits

```yaml
resources:
  requests:
    memory: "512Mi"
    cpu: "200m"
  limits:
    memory: "2Gi"
    cpu: "1000m"
```

### Monitoring

Monitor these metrics:
- Mail queue size
- Delivery success rate
- Disk usage
- CPU/Memory usage
- Failed authentication attempts

### Backup

Backup these locations regularly:
- `/var/mail` - Email data (Maildir format)
- `/var/mail-state` - Configuration and state
- DKIM keys

### Security

- Enable fail2ban
- Keep docker-mailserver image updated
- Use strong passwords
- Enable SPF/DKIM/DMARC
- Monitor authentication failures
- Configure rate limiting

## Additional Domains

To add another domain:

```bash
# Generate DKIM for new domain
kubectl exec -n mail deployment/mailserver -- \
  setup config dkim domain newdomain.com

# Add DNS records for new domain (MX, SPF, DKIM, DMARC)

# Update bot SUPPORTED_DOMAINS environment variable
SUPPORTED_DOMAINS=yourdomain.com,newdomain.com
```

## Next Steps

1. Configure DNS records
2. Test email sending/receiving
3. Set up the Discord bot
4. Create email accounts via bot
5. Assign mailboxes to team members

## Resources

- [docker-mailserver Documentation](https://docker-mailserver.github.io/)
- [Email Deliverability Best Practices](https://www.mailgun.com/blog/deliverability/)
- [SPF/DKIM/DMARC Guide](https://www.cloudflare.com/learning/dns/dns-records/dns-dmarc-record/)

---

Need help? [Open an issue](https://github.com/Kingdragoncat/EMailBot/issues)
