// Provision the isolated QA bucket with separate publishing and read-only users.
// Run this file with "go run" from the pinned upstream MinIO source checkout so
// both client libraries are resolved from its go.mod and go.sum.
package main

import (
	"context"
	"fmt"
	"log"
	"net"
	"os"
	"time"

	madmin "github.com/minio/madmin-go/v3"
	"github.com/minio/minio-go/v7"
	"github.com/minio/minio-go/v7/pkg/credentials"
)

func env(name string) string {
	value := os.Getenv(name)
	if value == "" {
		log.Fatal("Missing ", name)
	}
	return value
}

func main() {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	endpoint := net.JoinHostPort("127.0.0.1", env("BCTC_MINIO_PORT"))
	bucket := env("BCTC_MINIO_BUCKET")
	if bucket != "astrofi-bctc-pdf-qa" {
		log.Fatal("Expected the dedicated QA bucket")
	}
	adminUser := env("BCTC_MINIO_ROOT_USER")
	adminSecret := env("BCTC_MINIO_ROOT_PASSWORD")
	store, err := minio.New(endpoint, &minio.Options{
		Creds: credentials.NewStaticV4(adminUser, adminSecret, ""),
	})
	check(err)
	admin, err := madmin.New(endpoint, adminUser, adminSecret, false)
	check(err)
	exists, err := store.BucketExists(ctx, bucket)
	check(err)
	if !exists {
		check(store.MakeBucket(ctx, bucket, minio.MakeBucketOptions{}))
	}
	publisher := env("BCTC_MINIO_ACCESS_KEY")
	verifier := env("BCTC_MINIO_READ_ACCESS_KEY")
	if publisher == adminUser || verifier == adminUser || publisher == verifier {
		log.Fatal("Expected distinct administrator, publisher and verifier identities")
	}
	provision(ctx, admin, bucket, "astrofi-bctc-publish", publisher,
		env("BCTC_MINIO_SECRET_KEY"), "[\"s3:GetObject\",\"s3:PutObject\"]")
	provision(ctx, admin, bucket, "astrofi-bctc-verify", verifier,
		env("BCTC_MINIO_READ_SECRET_KEY"), "[\"s3:GetObject\"]")
	fmt.Println("Private QA bucket provisioned with distinct publisher and verifier")
}

func provision(ctx context.Context, admin *madmin.AdminClient, bucket, name, user, secret, actions string) {
	policy := fmt.Sprintf("{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Action\":%s,\"Resource\":[\"arn:aws:s3:::%s/bctc/pdfs/*\"]},{\"Effect\":\"Allow\",\"Action\":[\"s3:ListBucket\",\"s3:GetBucketLocation\"],\"Resource\":[\"arn:aws:s3:::%s\"]}]}", actions, bucket, bucket)
	check(admin.AddUser(ctx, user, secret))
	check(admin.AddCannedPolicy(ctx, name, []byte(policy)))
	_, err := admin.AttachPolicy(ctx, madmin.PolicyAssociationReq{Policies: []string{name}, User: user})
	check(err)
}

func check(err error) {
	if err != nil {
		log.Fatal(err)
	}
}
